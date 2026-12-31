"""
services/proctoring/main.py
---------------------------
Entry point for running the proctoring service as its own process.

    PROCTORING_MODE=remote \
    PROCTORING_BASE_URL=https://proctoring.example.com \
    uvicorn services.proctoring.main:app --host 0.0.0.0 --port 10001

In that setup the main application must point PROCTORING_BASE_URL at this
process and leave PROCTORING_MODE=remote so it stops mounting its own copy.
"""
import os

from services.proctoring.app import create_proctoring_app

app = create_proctoring_app()

if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("PORT", "10001")))
