"""Vercel 진입점 (Flask 자동 감지): 모든 요청을 이 Flask 앱이 처리한다."""
from app import create_app

app = create_app()
