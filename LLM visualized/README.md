# LLM visualized

Watch a real language model think. It writes a story one word at a time while you see what it's paying attention to, what it expects next, and steer it live.

**▶ Open it:** https://raw.githack.com/AneeshSingh22/Projects/main/LLM%20visualized/index.html

Use Chrome or Edge on a laptop. The first load downloads the model (291 MB) from Hugging Face, and after that it's cached in your browser. Everything runs on your own machine: no server, no API key, no cost.

## What you can do

| Feature | What it shows |
| --- | --- |
| **Next word** | The model's real probabilities for the next token. It samples one, adds it, and repeats. |
| **Focus monitor** | Red highlights and the left-margin bars show which earlier words the newest word attended to (averaged over heads; pick a layer or all). |
| **Attention lock** | Click any word to multiply the attention paid to it inside every layer, so the story keeps returning to it. |
| **Vector steering: mood dial** | Drag the knob between *sad* and *happy*. The model's internal "happy minus sad" direction is added to every new word's vector. |
| **Vector steering: any concept** | Type a concept (dragon, ocean, birthday…) and set a strength to pull the story toward it. |
| **Rewind** | Drag the timeline back and release, then write again to explore an alternate future. |
| **Temperature** | Low = safe, predictable words. High = surprising ones. |

Keyboard: `Space` to write / pause.

## The model

[TinyStories-33M](https://huggingface.co/roneneldan/TinyStories-33M) is a small GPT-Neo model (4 layers, 16 attention heads, 768-dim vectors) trained on simple short stories. A smaller 8M version is available in the dropdown for faster loading.

## How it works

- `engine.js` reads the original PyTorch checkpoint in the browser (a small zip and pickle reader) and implements the GPT-Neo forward pass in plain JavaScript: embeddings, layer norm, multi-head attention (global and local windows), MLP with GELU, and a KV cache. Its output matches PyTorch to within about 1e-6 on logits and attention weights.
- Because the maths is our own code, the page can read the attention weights, add steering vectors to the residual stream, and boost attention for locked words. None of that is possible with a black-box runtime.
- `worker.js` runs the model in a Web Worker so the page stays smooth. The tokenizer comes from [transformers.js](https://github.com/huggingface/transformers.js).
- Steering vectors are found live: the model reads a happy and a sad sentence, and the difference between its average internal vectors becomes the "mood" direction.

Inspired by the "Realtime LLM Vector Steering" project from the MIT Media Lab.
