- **Promises:**

  - `tokenizers` is capped below 1 in `pyproject.toml` (`>=0.15,<1`): tokenizers 1.0.0 removed `Tokenizer.enable_truncation`, which chromadb's ONNX MiniLM embedder calls, so the embedding warm-up in the image build failed.
