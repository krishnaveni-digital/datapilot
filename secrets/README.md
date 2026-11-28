# secrets/

Holds secret values as separate files. **Everything in this folder except this README is git-ignored.**

| File | What to put in it |
|---|---|
| `openai_api_key.txt` | Your OpenAI API key, as one line (no quotes, no `OPENAI_API_KEY=` prefix) |

The app reads `secrets/openai_api_key.txt` first. If that file is missing or empty, it falls back to the
`OPENAI_API_KEY` environment variable. In Docker Compose the same file is mounted as a Docker secret at
`/run/secrets/openai_api_key`. It is never baked into an image and never passed to the code sandbox.
