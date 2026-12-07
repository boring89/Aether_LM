import logging


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(f"aether.{name}")


def configure(level: int | str = logging.INFO) -> None:
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
