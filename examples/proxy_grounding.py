"""MiniCS grounding proxy — OpenAI SDK example (curl alternative in docs/proxy.md).

Start the proxy with the cloud LLM configured by environment:

    export LLM_BASE_URL=https://your-cloud-llm/v1
    export LLM_API_KEY=sk-...
    export LLM_MODEL=your-model
    export LLM_ACCOUNT_ID=acc-42            # optional extra header (X-Account-Id)
    export PROXY_API_KEY=proxy-key-123      # clients authenticate against the proxy
    minics proxy --port 8766

Then run this script (requires `pip install openai`):

    python examples/proxy_grounding.py

Equivalent curl:

    curl -X POST http://127.0.0.1:8766/v1/chat/completions \
      -H 'Content-Type: application/json' \
      -H "Authorization: Bearer $PROXY_API_KEY" \
      -d '{"model": "minics",
           "messages": [{"role": "user", "content": "¿Cuál es el plazo de prescripción?"}],
           "rag": {"collection": "minics", "top_k": 8, "grounding": "strict"}}'
"""

from __future__ import annotations

import os

from openai import OpenAI


def main() -> None:
    base_url = os.environ.get("MINICS_PROXY_URL", "http://127.0.0.1:8766/v1")
    client = OpenAI(base_url=base_url, api_key=os.environ.get("PROXY_API_KEY", "any-key"))
    question = "¿Cuál es el plazo de prescripción de la deuda tributaria?"

    reply = client.chat.completions.create(
        model="minics",
        messages=[{"role": "user", "content": question}],
        extra_body={"rag": {"collection": "minics", "top_k": 8, "grounding": "strict"}},
    )
    print("answer:", reply.choices[0].message.content)
    grounding = (reply.model_extra or {}).get("grounding", {})
    print("applied:", grounding.get("applied"), "mode:", grounding.get("mode"))
    for source in grounding.get("sources", []):
        print(
            f"  - [{source['id']}] {source['title']} — {source['unit']} "
            f"(grounded={source['grounded']})"
        )

    print("\nstreaming (grounding arrives on the first chunk):")
    stream = client.chat.completions.create(
        model="minics",
        stream=True,
        messages=[{"role": "user", "content": question}],
        extra_body={"rag": {"collection": "minics", "top_k": 8, "grounding": "strict"}},
    )
    for chunk in stream:
        first_grounding = (chunk.model_extra or {}).get("grounding")
        if first_grounding:
            print("sources:", [s["unit"] for s in first_grounding.get("sources", [])])
        if chunk.choices and chunk.choices[0].delta.content:
            print(chunk.choices[0].delta.content, end="")
    print()


if __name__ == "__main__":
    main()
