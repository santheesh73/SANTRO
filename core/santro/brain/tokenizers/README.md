# Bundled tokenizer data

`cl100k_base.tiktoken` is the BPE rank file that `tiktoken` (MIT licence) loads for the
`cl100k_base` encoding, originally published by OpenAI at
`https://openaipublic.blob.core.windows.net/encodings/cl100k_base.tiktoken`.

LiteLLM loads this encoding on every call. Santro ships it so the file is never downloaded at
runtime (privacy, offline use). `santro.brain.llm.install_offline_tokenizers` serves it and
verifies its SHA-256 against tiktoken's expected hash
(`223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7`).
