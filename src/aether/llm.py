import requests

LLM_URL = "http://localhost:8080/v1/chat/completions"

def chat(msg):
    response = requests.post(
        LLM_URL,
        json={
            "messages": [
                {
                    "role": "user",
                    "content": msg
                }
            ],
            "temperature": 0.7
        }
    )

    data = response.json()

    if "error" in data:
        raise Exception(data["error"])

    return data["choices"][0]["message"]["content"]