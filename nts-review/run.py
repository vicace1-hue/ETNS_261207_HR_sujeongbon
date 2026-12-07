"""실행: 개발  -> python run.py [--port 5050]
         운영  -> python run.py --prod [--port 5000]   (waitress, debug 꺼짐)"""
import os
import sys

from app import create_app

app = create_app()


def _port(default=5000):
    if "--port" in sys.argv:
        return int(sys.argv[sys.argv.index("--port") + 1])
    return int(os.environ.get("PORT", default))


if __name__ == "__main__":
    if "--prod" in sys.argv:
        from waitress import serve
        serve(app, host="0.0.0.0", port=_port())
    else:
        app.run(host="127.0.0.1", port=_port(), debug=False)
