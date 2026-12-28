"""Isolated PocketSphinx worker. Input is bounded mono s16le, never a filename or candidate."""

import hashlib
import json
import os
import sys
from importlib.metadata import version
from pathlib import Path


def _sha256(path):
    if path.resolve() != path or not path.is_file():
        raise ValueError("invalid bundled model")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _decode(ps, pcm, hmm, lm, lexicon):
    # The unrestricted language model can return words even on digital silence.
    vad = ps.Vad(mode=0, sample_rate=16000, frame_length=0.03)
    size = vad.frame_bytes
    if not any(vad.is_speech(pcm[i : i + size]) for i in range(0, len(pcm) - size + 1, size)):
        return ""
    decoder = ps.Decoder(hmm=str(hmm), lm=str(lm), dict=str(lexicon), samprate=16000, loglevel="ERROR")
    decoder.start_utt()
    decoder.process_raw(pcm, full_utt=True)
    decoder.end_utt()
    hypothesis = decoder.hyp()
    return hypothesis.hypstr if hypothesis else ""


def main():
    os.environ.pop("POCKETSPHINX_PATH", None)
    release = version("pocketsphinx")
    if release != "5.1.1":
        raise ValueError("unsupported PocketSphinx version")
    import pocketsphinx as ps

    root = Path(ps.__file__).resolve().parent / "model" / "en-us"
    hmm = root / "en-us"
    lm, lexicon = root / "en-us.lm.bin", root / "cmudict-en-us.dict"
    files = [lm, lexicon, *(p for p in hmm.iterdir() if p.name != "README")]
    manifest = {str(p.relative_to(root)): _sha256(p) for p in files}
    result = dict(
        version=release,
        sha256=hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest(),
        decoder_sha256=_sha256(Path(ps.pocketsphinx.__file__).resolve()),
    )
    if sys.argv[1:] != ["--describe"]:
        pcm = sys.stdin.buffer.read(768001)
        if not 0 < len(pcm) <= 768000 or len(pcm) % 2:
            raise ValueError("invalid PCM length")
        result["text"] = _decode(ps, pcm, hmm, lm, lexicon)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
