"""Optional local libraries in their own uv environment. No Desk API/session keys."""
from __future__ import annotations
import json
from pathlib import Path
import sys
import wave


def retrieve(notes, query):
    # Use Mem0's local embedding and vector adapters directly. No LLM extraction,
    # remote sync, or second persistent copy of notes after editing/deletion.
    from mem0.vector_stores.qdrant import Qdrant
    from mem0.embeddings.fastembed import FastEmbedEmbedding
    from mem0.configs.embeddings.base import BaseEmbedderConfig
    from qdrant_client import QdrantClient

    embedder = FastEmbedEmbedding(BaseEmbedderConfig(
        model="sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2", embedding_dims=384))
    client = QdrantClient(":memory:")
    try:
        store = Qdrant(collection_name="notes", embedding_model_dims=384, client=client)
        vectors = [v.tolist() for v in embedder.dense_model.embed([query, *(n['text'] for n in notes)])]
        store.insert(vectors[1:], ids=[n['id'] for n in notes], payloads=[{'note': n['id']} for n in notes])
        return [r.id for r in store.search(query, vectors[0], top_k=8)]
    finally:
        client.close()


def timed_segments(segments):
    """pywhispercpp returns centiseconds. Keep the original text for later corrections."""
    rows = []
    for segment in segments:
        start, end, raw = segment.t0, segment.t1, segment.text
        if (type(start) is not int or type(end) is not int or not 0 <= start <= end <= 180000
                or not isinstance(raw, str) or (rows and start * 10 < rows[-1]["start_ms"])):
            raise ValueError("받아쓰기 구간의 시간을 확인하세요.")
        if raw.strip():
            rows.append(dict(start_ms=start * 10, end_ms=end * 10, text=raw))
    if not rows:
        raise ValueError("음성에서 문장을 찾지 못했습니다.")
    return rows


def transcribe(path, model):
    import miniaudio
    import numpy as np
    from pywhispercpp.model import Model
    # Decode locally. Do not use ffmpeg or shell interpolation of user paths.
    if not 0 < miniaudio.get_file_info(path).duration <= 1800:
        raise ValueError('30분 이내의 음성을 선택하세요.')
    with Path(path).open('rb') as f:
        raw = f.read(100 * 1024**2 + 1)
    if len(raw) > 100 * 1024**2:
        raise ValueError("100 MiB 이하의 음성 파일을 선택하세요.")
    audio = miniaudio.decode(raw, output_format=miniaudio.SampleFormat.FLOAT32, nchannels=1, sample_rate=16000)
    if not 0 < len(audio.samples) <= 1800 * 16000:
        raise ValueError("30분 이내의 음성을 선택하세요.")
    decoder = Model(model, print_progress=False, print_realtime=False, language='auto', n_threads=4)
    return timed_segments(decoder.transcribe(np.frombuffer(audio.samples, dtype=np.float32)))


def document(path):
    from docling.document_converter import DocumentConverter
    result = DocumentConverter().convert(Path(path), max_num_pages=250, max_file_size=100*1024**2)
    if Path(path).suffix.lower() == '.pdf' and getattr(result.document, 'tables', None):
        # The worker runs with -I. Never add the input directory or cwd to sys.path.
        import runpy
        module = Path(__file__).resolve().with_name('document_tables.py')
        return runpy.run_path(str(module))['export_markdown'](result.document)
    return result.document.export_to_markdown()


def main():
    request = json.load(sys.stdin)
    action = request['action']
    output = Path(sys.argv[1])
    if action == 'piper':
        from piper_tts import PiperVoice
        voice = PiperVoice.load(request['model'])
        with wave.open(str(output), 'wb') as audio:
            voice.synthesize_wav(request['text'], audio)
        return
    if action == 'mem0':
        text = json.dumps(retrieve(request['notes'], request['query']))
    elif action == 'whisper':
        rows = transcribe(request['path'], request['model'])
        text = 'WHISPER1\n' + json.dumps(dict(segments=rows, count=len(rows)), ensure_ascii=False)
    elif action == 'docling':
        text = document(request['path'])
    else:
        raise ValueError('Unknown local tool')
    # Publish text only when the entire worker output is available.
    temp = output.with_suffix('.partial')
    temp.write_bytes(text.encode('utf-8'))
    temp.replace(output)


if __name__ == '__main__':
    main()
