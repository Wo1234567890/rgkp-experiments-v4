import json
import time

from openai import OpenAI


def probe_openai(
    payload,
    system_prompt,
    model,
    reasoning_effort="medium"
):
    client = OpenAI(
        timeout=120,
        max_retries=0
    )

    start = time.monotonic()

    response = client.responses.create(
        model=model,
        instructions=system_prompt,
        input=json.dumps(payload, ensure_ascii=False),
        reasoning={"effort": reasoning_effort},
        max_output_tokens=2048,
        store=False
    )

    raw = response.output_text.strip()
    answer = raw.upper()

    valid = (
        answer in ["A", "B", "C", "D"]
        and response.status == "completed"
        and response.model == model
    )

    return {
        "input": payload,
        "model": response.model,
        "provider": "openai",
        "reasoning_effort": reasoning_effort,
        "raw_response": raw,
        "answer": answer if valid else None,
        "valid": valid,
        "stop_reason": (
            "end_turn"
            if response.status == "completed"
            else response.status
        ),
        "response_status": response.status,
        "wall_time_sec": time.monotonic() - start,
        "usage": response.usage.model_dump()
    }


def count_openai_tokens(text, model):
    client = OpenAI(
        timeout=120,
        max_retries=0
    )

    response = client.responses.input_tokens.count(
        model=model,
        input=text
    )

    return response.input_tokens
