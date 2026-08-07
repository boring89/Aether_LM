from pathlib import Path

from .base import tool

class ReadFileTool(tool):

    @property
    def name(self):
        return "read_file"

    @property
    def description(self):
        return "Read text file content"

    def execute(self, path):

        file = Path(path)

        if not file.exists():
            return f"File not found: {path}"

        return file.read_text()