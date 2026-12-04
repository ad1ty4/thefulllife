from dataclasses import dataclass


def current_user():
    pass


@dataclass(frozen=True)
class User:
    sub: str
