"""정답을 추론에 보내지 않고, 검증된 로컬 기록으로 같은 평가를 이어서 수행한다."""
import hashlib
import json
import os
from pathlib import Path
import tempfile
from workflows import EFFORTS, check_cancel, user_text, system_prompt, budget
from assistant_tools import AutoTools
from review_run import recommend, routing_samples


def _digest(data):
    payload = json.dumps(data, ensure_ascii=False, sort_keys=True, allow_nan=False)
    return hashlib.sha256(payload.encode()).hexdigest()


def _expected(case):
    return case.get('answer', case.get('gold_answer', ''))


def _key(scope, config, questions, answers, fingerprints=None):
    # 추천 시 본문·설정 원문 없이도 완료된 문항과 정답을 파일명에 대조할 수 있게 한다.
    grading = [(q.get('qa_id'), q.get('question'), a) for q, a in zip(questions, answers, strict=True)]
    if fingerprints is None:
        return _digest(['assessment-v2', scope, config, grading])
    return _digest(['assessment-v3', scope, config, grading, fingerprints])


def _model_input(question, context):
    if not isinstance(context, str):
        raise ValueError('문항 본문을 문자열로 입력하세요.')
    return [dict(role='user', content=f"다음 자료에 근거해 답만 짧게 적으세요.\n{context}\n\n질문: {question}")]


def _fingerprint(case, shared, settings_hash):
    # 순서·묶음이 달라도 동일 입력은 한 번만 센다. 답안은 추론 입력에서 분리한다.
    messages = _model_input(case['question'], shared or case.get('context', ''))
    return dict(input_hash=_digest(messages), settings_hash=settings_hash,
                case_hash=_digest([case.get('qa_id'), case['question'], _expected(case)]))


def _config(source):
    return source.get('model'), source.get('effort'), source.get('pathway', 'model')


def _grade(expected, answer):
    if not isinstance(answer, str) or not answer.strip():
        raise ValueError('평가 응답이 비어 있습니다.')
    if expected == '':
        return None
    targets = expected if isinstance(expected, list) else [expected]
    return any(str(a).strip() == answer.strip() for a in targets)


def _save(destination, data):
    data = dict(data, checksum=_digest(data))
    destination.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w',encoding='utf-8',suffix='.tmp',dir=destination.parent,delete=False) as stream:
        name = Path(stream.name)
        try:
            json.dump(data,stream,ensure_ascii=False,allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            stream.close()
            name.unlink(missing_ok=True)
            raise
    try:
        os.replace(name,destination)
    finally:
        name.unlink(missing_ok=True)


def _load(checkpoint, req=None):
    """재개와 추천 모두 파일 전체를 검증한다. 재개할 때는 요청 원본과도 대조한다."""
    if checkpoint.is_symlink():
        raise ValueError('평가 기록의 실제 파일을 확인하세요.')
    data = json.loads(checkpoint.read_text('utf-8'))
    if not isinstance(data, dict) or data.get('key') != checkpoint.stem:
        raise ValueError('이전 평가 기록이 다릅니다.')
    rows, total, status = data.get('rows'), data.get('total'), data.get('status')
    if (not isinstance(rows, list) or type(total) is not int or not 1 <= total <= 20
            or type(data.get('next')) is not int or data['next'] != len(rows) or len(rows) > total
            or status not in ('진행 중', '중단', '실패', '완료') or (status == '완료') != (len(rows) == total)
            or (req is not None and total != len(req['cases']))):
        raise ValueError('평가 기록의 진행 상태가 올바르지 않습니다.')

    config = _config(req) if req is not None else None
    for i, row in enumerate(rows):
        if not isinstance(row, dict) or 'expected' not in row or 'match' not in row:
            raise ValueError('평가 기록에 채점 정보가 없습니다.')
        if config is None:
            config = _config(row)
        model, effort, path = config
        if (not isinstance(model, str) or effort not in EFFORTS.get(model, ())
                or path not in ('model', 'agent', 'docs') or 'pathway' not in row or _config(row) != config):
            raise ValueError('평가 기록의 모델이나 설정이 다릅니다.')
        expected = row['expected']
        if req is not None:
            case = req['cases'][i]
            expected = _expected(case)
            if (row.get('qa_id') != case.get('qa_id') or row.get('question') != case['question']
                    or row['expected'] != expected):
                raise ValueError('평가 기록의 문항이나 정답이 다릅니다.')
        hit = _grade(expected, row.get('answer'))
        if row['match'] is not hit or row.get('kind') != recommend(row.get('question'))['kind']:
            raise ValueError('평가 기록의 채점 결과나 문항 유형이 다릅니다.')
    fingerprints = None
    fields = ('input_hash', 'settings_hash', 'case_hash')
    if any(field in r for r in rows for field in fields):
        fingerprints = [{k: r.get(k) for k in fields} for r in rows]
        if any(r['pathway'] != 'model' or r.get('case_hash') != _digest(
                [r.get('qa_id'), r['question'], r['expected']]) for r in rows):
            raise ValueError('평가 기록의 문항 식별 정보가 다릅니다.')
    if status == '완료' and _key(data.get('scope'), config, rows, [r['expected'] for r in rows],
                               fingerprints) != data['key']:
        raise ValueError('평가 기록과 원래 문항 구성이 다릅니다.')
    if data.pop('checksum', None) != _digest(data):
        raise ValueError('평가 기록의 내용이 변경되었습니다.')
    return data


def run(desk, req, shared):
    path = req.get('pathway','model')
    if path not in ('docs','model','agent'):
        raise ValueError('평가 경로를 확인하세요.')
    cases = req['cases']
    # 이전 형식은 응답 변경을 검출할 수 없어 원본을 보존하고 새 파일에서 평가한다.
    scope = _digest([shared, cases, desk.cfg, req.get('qwen_profile')])
    answers = [_expected(case) for case in cases]
    key = _key(scope, _config(req), cases, answers)
    folder = desk.db.path.parent/'evaluations'
    checkpoint = folder/(key+'.json')
    resume = req.get('resume') is True
    fingerprints = None
    # 기존 v2 기록은 같은 파일에서 재개한다. 입력 해시가 없는 행은 추천에서 제외한다.
    if path == 'model' and resume and not checkpoint.is_file():
        settings_hash = _digest([desk.cfg, req.get('qwen_profile')])
        fingerprints = [_fingerprint(c, shared, settings_hash) for c in cases]
        key = _key(scope, _config(req), cases, answers, fingerprints)
        checkpoint = folder/(key+'.json')
    rows = _load(checkpoint, req)['rows'] if resume and checkpoint.is_file() else []
    if fingerprints is not None and any(
            row.get(k) != v for row, fp in zip(rows, fingerprints) for k, v in fp.items()):
        raise ValueError('저장된 평가 입력 또는 설정이 다릅니다.')

    def save(status, **extra):
        if resume:
            _save(checkpoint, dict(key=key, scope=scope, rows=rows, total=len(cases), next=len(rows), status=status, **extra))

    for i in range(len(rows), len(cases)):
        case = cases[i]
        try:
            check_cancel(desk.cancel)
            desk.update_job({'step':f'평가 {i+1}/{len(cases)} · {path}'})
            question = case['question']
            context = shared or case.get('context','')
            if not isinstance(context,str):
                raise ValueError('문항 본문을 문자열로 입력하세요.')
            evidence = []
            if path == 'model':
                messages = _model_input(question, context)
            else:
                # 사용자 대화, 메모, 프로젝트·웹 접근 없이 실제 모드의 문서 계산과 발췌를 사용.
                doc = [dict(title='평가 자료',body=context)] if context else []
                tools = AutoTools(desk.tools,desk.projects).run(path,question,'',doc,{},cancel=desk.cancel)
                check_cancel(desk.cancel)
                evidence = tools['references']
                messages=[dict(role='system',content=system_prompt(req['model'],path)),
                          dict(role='user',content=user_text(question,doc,tools['context']))]
            reply, seconds = desk.generate(req['model'],budget(messages),req['effort'],
                cancel=desk.cancel, on_event=lambda e:check_cancel(desk.cancel),
                qwen_profile=req.get('qwen_profile'))
            check_cancel(desk.cancel)
            if reply.get('finish'):
                raise ValueError('본문이 잘려 채점하지 않았습니다.')
            expected = _expected(case)
            rows.append(dict(model=req['model'],qa_id=case.get('qa_id'),question=question,expected=expected,
                             answer=reply['text'],match=_grade(expected, reply['text']),seconds=seconds,
                             effort=req['effort'],pathway=path,kind=recommend(question)['kind'],evidence=evidence,
                             **(fingerprints[i] if fingerprints is not None else {})))
        except Exception as exc:
            cancelled = isinstance(exc, InterruptedError) or desk.cancel.is_set()
            save('중단' if cancelled else '실패', error=str(exc)[:250])
            raise
        save('완료' if len(rows) == len(cases) else '진행 중')
    return {'text':json.dumps(rows,ensure_ascii=False,indent=2), 'checkpoint':key if resume else None}


def _completed_rows(folder):
    with os.scandir(folder) as files:
        for entry in files:
            try:
                if (not entry.name.lower().endswith('.json') or not entry.is_file(follow_symlinks=False)
                        or entry.stat().st_size > 20*1024**2):
                    continue
                item = _load(Path(entry.path))
                if item['status'] == '완료' and item['rows'][0]['pathway'] == 'model':
                    yield from item['rows']
            except (OSError, ValueError, RecursionError):
                continue


def records(directory, *, stream=False):
    """기존 진단용 원본 조회는 목록을 반환하고, 추천은 파일별로 읽는다."""
    folder = directory/'evaluations'
    if not folder.is_dir():
        return []
    rows = _completed_rows(folder)
    return rows if stream else list(rows)


def routing_records(directory, cfg):
    """파일 수나 수정 시각에 관계없이 현재 기본 프로필의 공통 표본을 찾는다."""
    rows = records(directory, stream=True)
    if not rows:
        return []
    settings = _digest([cfg, None])
    return routing_samples(row for row in rows if row.get('settings_hash') == settings)
