# Task model fixtures

These small fixtures are for deterministic functionality checks. They are not a representative speech/OCR quality dataset. In particular **WER on synthetic speech is only a sanity check**, not a model-quality metric. No macOS system voice was used.

| Files | Source / generator | Voice | License |
| --- | --- | --- | --- |
| `jfk.wav` | Official whisper.cpp sample at commit `96ec4d9823e9d0211944172da35f9f29134af990`, `samples/jfk.wav`; excerpt from John F. Kennedy's inaugural address | JFK recording | US public domain |
| `kokoro-en-0.wav`, `kokoro-en-11.wav` | Official sherpa-onnx `tts-models/kokoro-int8-multi-lang-v1_0.tar.bz2`, generated offline with sherpa-onnx v2.0.3 | Numeric speaker IDs 0 and 11, two different voices | Apache-2.0 model and engine |
| `two-speakers-en.wav` | Locally assembled alternating Kokoro voices 0, 11, 0, 11, separated by 0.5 s; 16 kHz mono PCM16 | 0 and 11 | Apache-2.0 source model; locally authored sequence |
| `vosk-ru-0.wav` | Official `https://alphacephei.com/vosk/models/vosk-model-tts-ru-0.9-multi.zip`; Vosk TTS source commit `b492223c8747a24499e4c1ae905800e85ab887b4` is recorded in the catalog's fixture provenance | Numeric voice 0 | Apache-2.0, explicitly stated in the archive root README and nested BERT README |
| `document.png`, `document.pdf` | Locally rendered synthetic page using the preinstalled STIX Two Text font (`/System/Library/Fonts/Supplemental/STIXTwoText.ttf`), whose embedded license and the official https://stixfonts.org/ state SIL OFL-1.1. The font itself is not redistributed; the PDF has two identical test pages | N/A | Locally authored fixture CC0-1.0; font SIL OFL-1.1 |

English voice 0: “The meeting starts at nine. Alice will send the project report on Friday.”

English voice 11: “Thank you Alice. Bob will review the report and confirm the next meeting.”

Russian voice 0: “Привет мир. Это проверка русского синтеза речи.” It was generated with the pinned Vosk synthesizer/weights using ONNX Runtime CPU and a minimal WordPiece tokenizer for this exact sentence. The source, model and complete archive hashes are recorded in catalog `fixture_sources` and `provenance.json`.

For Vosk, publisher MD5 `2f8b6dbf64e912f9ee7eda50ba2d3c80` was validated **before** computing SHA-256 `0aa332451ce46bfdbd620e74765fc16a4087988067c299969121ed0f8ed5bdf2`. The catalog marks MD5 as publisher-provided and SHA-256 as `computed_on_first_download`, with date and URL. The public Vosk models page was inspected and supplied no separate TTS weights-license row; the exact archive README explicitly licenses these model files under Apache-2.0. Neither inspected source mentions training-data restrictions. The downloaded archive is retained in the owner's model cache and is not deleted by the round.

`provenance.json` contains exact generated-file sizes, hashes, durations, source URLs, model and voice IDs. `two-speakers-en.json` contains reference turn boundaries; `document.json` contains the synthetic reference text and nonce. Aggregate fixture media is below 5 MB. No transcript or OCR input is copied into round evidence.

foreground.png: deterministic 256 × 256 RGBA geometric illustration created for this project; solid foreground, background and a transparent corner. No external image or model. Covered by the repository license. Background-removal qualification checks dimensions, actual alpha and preservation of existing transparency; this is a functionality check, not a segmentation quality benchmark.
