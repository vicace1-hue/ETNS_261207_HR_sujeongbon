from . import y2026
from .base import ParseError, ParseResult

PARSERS = {2026: y2026}


def get_parser(year):
    """귀속연도에 맞는 파서. 해당 연도 모듈이 없으면 가장 최근 모듈을 쓴다."""
    if year in PARSERS:
        return PARSERS[year]
    return PARSERS[max(PARSERS)]


__all__ = ["get_parser", "ParseError", "ParseResult"]
