"""Run the optional local Qwen3-TTS setup outside the main program's Python."""
import base64
import contextlib
import io
import json
from pathlib import Path
import sys
import traceback


def main():
    source = Path(sys.argv[1])
    sys.path.insert(0, str(source))
    wire = sys.stdout
    engine = stream = anchor = None
    with contextlib.redirect_stdout(sys.stderr):
        import numpy
        import soundfile
        from qwen3_tts_gguf.inference import TTSEngine, TTSConfig

        reference = Path('reference.wav').resolve()
        # One codec frame covers 80 ms of audio, so 1,125 frames cover the 90-second reply limit.
        config = TTSConfig(max_steps=1125, temperature=.6, sub_temperature=.6, seed=42, sub_seed=45, streaming=False)
        try:
            for line in sys.stdin:
                try:
                    request = json.loads(line)
                    if engine is None:
                        engine = TTSEngine(model_dir=str(source / 'model-base-small'), onnx_provider='CPU',
                                           llm_use_gpu=True, subprocess_decoder=False, chunk_size=48)
                        stream = engine.create_stream()
                    key = request['clip'], request['caption']
                    if key != anchor:
                        reference.write_bytes(base64.b64decode(key[0], validate=True))
                        try:
                            if not stream.set_voice(reference, key[1]):
                                raise ValueError('Invalid reference')
                        finally:
                            reference.unlink(missing_ok=True)
                        anchor = key
                    result = stream.clone(text=request['text'], language=request['language'], zero_shot=False, config=config)
                    if result is None or len(result.codes) >= config.max_steps:
                        raise ValueError('Incomplete synthesis')
                    if (not len(result.audio) or not numpy.all(numpy.isfinite(result.audio))
                            or not numpy.any(numpy.abs(result.audio) > .005)):
                        raise ValueError('Invalid synthesized audio')
                    output = io.BytesIO()
                    soundfile.write(output, result.audio, 24000, format='WAV', subtype='PCM_16')
                    response = {'audio': base64.b64encode(output.getvalue()).decode('ascii')}
                except Exception:
                    traceback.print_exc()
                    response = {'error': True}
                print(json.dumps(response), file=wire, flush=True)
        finally:
            if stream is not None:
                stream.shutdown()
            if engine is not None:
                engine.shutdown()


if __name__ == '__main__':
    main()
