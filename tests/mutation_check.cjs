'use strict';

// T29. node tests/mutation_check.cjs (Python과 Node가 PATH에 있어야 한다).
// 기존 화면 검사를 먼저 측정한 뒤, 미검출 사례에만 추가 텍스트 검사를 적용한다.
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {spawnSync} = require('node:child_process');
const {performance} = require('node:perf_hooks');

// 파일, 원문, 대체문, 실패해야 할 시나리오. 각 원문은 정확히 한 번 나타나야 한다.
const cases = [
  ['studio.js', 'return esc(s).replace', 'return s.replace', '일반 답변 이스케이프'],
  ['studio.js', 'esc(part.trimEnd())', 'part.trimEnd()', '코드 답변 이스케이프'],
  ['lab.js', 'data.different_sources?', '!data.different_sources?', '링크 차이 표시'],
  ['studio.js', 'picture.photos.length>1', 'picture.photos.length>2', '변경 없는 시작과 다중 첨부'],
  ['desk.js', 'picture===photo&&', '', '이미지'],
  ['desk.js', 'options.web_query&&!confirm(', 'options.web_query&&confirm(', '승인 거부 및 다시 전송'],
];

// 임시 사본의 마지막 스크립트 뒤에서 실제 렌더러를 호출한다. DOM으로 해석하지 않는다.
function checkText() {
  for (const [name, input, tag] of [
    ['일반 답변 이스케이프', '**<em>항목 & 값</em>**', 'strong'],
    ['코드 답변 이스케이프', '```text\n<em>항목 & 값</em>\n```', 'code'],
  ]) {
    const html = answerText(input);
    try {
      assert.ok(html.includes(`<${tag}>&lt;em&gt;항목 &amp; 값&lt;/em&gt;</${tag}>`));
      assert.ok(!html.includes('<em>'));
    } catch (error) {
      console.error(name, error.stack);
      process.exitCode = 1;
    }
  }
}

function run(dir, sources, extra, expected) {
  for (const [name, body] of Object.entries(sources)) {
    const tail = extra && name === 'desk.js' ? `\n;(${checkText})();\n` : '';
    fs.writeFileSync(path.join(dir, 'static', name), body + tail);
  }
  const child = spawnSync(process.env.PYTHON || 'python',
    ['-I', '-B', '-X', 'utf8', 'tests/check_fix_08.py'], {
      cwd: dir, encoding: 'utf8', timeout: 35000, windowsHide: true,
      env: {...process.env, PATH: path.dirname(process.execPath) + path.delimiter + process.env.PATH},
    });
  if (child.error) throw child.error;
  const finished = /^\d+개 화면 시나리오 통과$/m.test(child.stdout);
  if (finished && child.status === 0) return false;
  // 구문 오류, 타임아웃, 관련 없는 예외는 검출 실적으로 집계하지 않는다.
  if (expected && finished && child.status === 1 &&
      child.stderr.split(/\r?\n/).some(line => line.startsWith(expected + ' AssertionError'))) {
    return true;
  }
  throw Error(`${expected || '기준 검사'} 실행 오류 (exit=${child.status})\n${child.stderr.slice(0, 1200)}`);
}

function main() {
  const start = performance.now();
  const sources = {};
  for (const name of ['lab.js', 'studio.js', 'desk.js']) {
    sources[name] = fs.readFileSync(path.join(__dirname, '..', 'static', name), 'utf8');
  }
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'model-desk-t29-'));
  const results = [];
  try {
    fs.mkdirSync(path.join(dir, 'static'));
    fs.mkdirSync(path.join(dir, 'tests'));
    fs.copyFileSync(path.join(__dirname, 'check_fix_08.py'), path.join(dir, 'tests', 'check_fix_08.py'));
    run(dir, sources, false);
    run(dir, sources, true);
    for (const [file, before, after, scenario] of cases) {
      const t = performance.now();
      if (sources[file].split(before).length !== 2) throw Error(`${file} 변이 위치 확인 필요 · ${scenario}`);
      const changed = {...sources, [file]: sources[file].replace(before, after)};
      const status = run(dir, changed, false, scenario) ? 'detected'
        : run(dir, changed, true, scenario) ? 'detected_extra' : 'survived';
      results.push({file, scenario, status, ms: Math.round(performance.now() - t)});
    }
  } finally {
    fs.rmSync(dir, {recursive: true, force: true});
  }
  const count = status => results.filter(r => r.status === status).length;
  const existing = count('detected'), survived = count('survived');
  console.log(JSON.stringify({node: process.version, total: results.length, existing, survived,
    existingRate: existing / results.length, combinedRate: 1 - survived / results.length,
    ms: Math.round(performance.now() - start), results}, null, 2));
  if (survived) process.exitCode = 1;
}

try {
  main();
} catch (error) {
  console.error(error.message);
  process.exitCode = 2;
}
