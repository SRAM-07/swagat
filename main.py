"""Run the server: python main.py"""

import uvicorn

from receptionist.config import Settings
from receptionist.main import create_app

settings = Settings()
app = create_app(settings)

if __name__ == "__main__":
    if not settings.public_host:
        print("Warning: PUBLIC_HOST is not set, so Twilio cannot reach the WebSocket. See README.")
    print(f"Swagat listening on port {settings.port}")
    print(f"Twilio voice webhook: https://{settings.public_host}/twiml")
    print(f"Dashboard:            https://{settings.public_host}/dashboard")
    uvicorn.run(app, host="0.0.0.0", port=settings.port)
