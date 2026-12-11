Source: https://alphacephei.com/vosk/models/vosk-model-tts-ru-0.9-multi.zip
SHA-256: 0aa332451ce46bfdbd620e74765fc16a4087988067c299969121ed0f8ed5bdf2
Publisher MD5: 2f8b6dbf64e912f9ee7eda50ba2d3c80

Russian Vosk TTS model

Version 0.9

Metrics:

CER                0.6
FAD                0.810
UTMOS              3.290
Speaker Similarity 0.875
xRT CPU            0.35
xRT GPU            0.06

License: Apache 2.0

Changelog:

 * ASR alignment
 * No encoder, just duration predictor
 * Slightly thinner predictor width (160) to fit DiT hidden vector
 * Scale for diffusion loss (to not dominate on duration loss)

