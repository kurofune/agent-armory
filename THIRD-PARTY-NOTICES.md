# Third-party notices and credits

This repository includes third-party skills and adapts ideas from open-source projects. Third-party skills are not original work of this repository and keep the licences of their upstream sources (see `.skill-lock.json` and `bundles/*/skills-lock.json`). Some vendored copies carry local edits.

## Adapted workflows and principles

- **Commander, engineering principles, and adapted standalone skills** (`skills/commander/`, `principles/`, and adapted tools such as `how`, `why`, `blast-radius`, `architect`, `arena`, `swarm`, `interrogate`, `no-comments`, `correct`, `sharpen`, `benchmark-checklist`, `show-me-your-work`) are inspired by and adapted from **`pstack`** by **Lauren Tan (`@poteto`)**, originally published under the MIT License in Cursor's official plugins repository (`plugins/pstack/`).
- **Autonomous shipping and cross-model review skills** (`skills/council/`, `skills/review-loop/` — adapted from `sol-loop`, `skills/full-send/`, `skills/full-stop/`) are inspired by and adapted from **[`t3dotgg/tstack`](https://github.com/t3dotgg/tstack)** by **Theo Browne**, published under the MIT License.

## Vendored skills

| Skills | Source | Licence |
|---|---|---|
| `skills/frontend-design` | [anthropics/skills](https://github.com/anthropics/skills) | Apache-2.0 (`skills/frontend-design/LICENSE.txt`) |
| `skills/playwright-cli` | [microsoft/playwright-cli](https://github.com/microsoft/playwright-cli) | Apache-2.0 |
| `skills/grilling`, `skills/research`, `skills/teach`, `skills/writing-for-agents` | [mattpocock/skills](https://github.com/mattpocock/skills) | MIT (notice below) |
| `skills/herdr` | [ogulcancelik/herdr](https://github.com/ogulcancelik/herdr) | Apache-2.0 |
| `bundles/elevenlabs`: `music`, `sound-effects`, `speech-to-text`, `text-to-speech`, `voice-changer` | [elevenlabs/skills](https://github.com/elevenlabs/skills) | MIT (notice below) |
| `bundles/runpod`: `runpod`, `runpodctl`, and every `runpod-*` skill | [runpod/runpod-plugins-official](https://github.com/runpod/runpod-plugins-official) | Apache-2.0 |

The full text of the Apache License 2.0 is in `skills/frontend-design/LICENSE.txt`.

## Upstream MIT notices

### `pstack` (Lauren Tan / `@poteto`)

```text
MIT License

Copyright (c) 2026 Lauren Tan.

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

### `t3dotgg/tstack` (Theo Browne)

```text
MIT License

Copyright (c) 2026 Theo Browne

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

### `mattpocock/skills`

```text
MIT License

Copyright (c) 2026 Matt Pocock

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

### `elevenlabs/skills`

```text
MIT License

Copyright (c) 2024 ElevenLabs

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

Everything else in this repository is original work under the MIT licence in `LICENSE`.
