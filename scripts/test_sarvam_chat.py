from __future__ import annotations

import getpass
import os

from dotenv import load_dotenv
from sarvamai import SarvamAI


def main() -> None:
    load_dotenv(override=False)
    api_key = os.getenv("SARVAM_API_KEY") or getpass.getpass("Sarvam API key (hidden; used for this run only): ").strip()
    if not api_key:
        raise SystemExit("No Sarvam API key provided.")

    client = SarvamAI(api_subscription_key=api_key, timeout=30)
    response = client.chat.completions_v2(
        model=os.getenv("CLAUSE_LLM_MODEL", "sarvam-105b"),
        temperature=0,
        max_tokens=120,
        response_format={"type": "json_object"},
        messages=[
            {"role": "system", "content": "Return a short JSON object with keys summary and citations."},
            {"role": "user", "content": "Synthetic policy text: Clause 1 says eligible hospital charges are covered. Explain this in one short sentence and cite only clause 1."},
        ],
    )
    print(response.choices[0].message.content)


if __name__ == "__main__":
    main()

