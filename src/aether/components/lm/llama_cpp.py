import requests


class LlamaCppModel:
    """llama-server backend via its OpenAI-compatible chat completions API."""

    def __init__(self, url: str):
        self.url = url

    def chat(self, messages):

        response = requests.post(
            self.url,
            json={
                "messages": messages
            }
        )

        data = response.json()

        if "error" in data:
            raise Exception(data["error"])

        return data["choices"][0]["message"]["content"]
