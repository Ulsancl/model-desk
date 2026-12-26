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


def transcribe(path, model):
    import miniaudio
    import numpy as np
    from pywhispercpp.model import Model
    # Decode locally. Do not use ffmpeg or shell interpolation of user paths.
    raw = Path(path).read_bytes()
    if miniaudio.get_file_info(path).duration > 1800:
        raise ValueError('30분 이내의 음성을 선택하세요.')
    audio = miniaudio.decode(raw, output_format=miniaudio.SampleFormat.FLOAT32, nchannels=1, sample_rate=16000)
    decoder = Model(model, print_progress=False, print_realtime=False, language='auto', n_threads=4)
    return '\n'.join(s.text.strip() for s in decoder.transcribe(np.frombuffer(audio.samples, dtype=np.float32)))


def document(path):
    from docling.document_converter import DocumentConverter
    result = DocumentConverter().convert(Path(path), max_num_pages=250, max_file_size=100*1024**2)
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
        text = transcribe(request['path'], request['model'])
    elif action == 'docling':
        text = document(request['path'])
    else:
        raise ValueError('Unknown local tool')
    output.write_text(text, encoding='utf-8')


if __name__ == '__main__':
    main()
