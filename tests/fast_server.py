"""The real server with three-second wheel rounds, for test_server: python -m tests.fast_server PORT"""
import sys

import uvicorn

from game_service.api import create_app
from game_service.games import Wheel

if __name__ == "__main__":
    uvicorn.run(create_app(games=[Wheel(2, 1)]), port=int(sys.argv[1]), access_log=False, timeout_keep_alive=75,
                timeout_graceful_shutdown=1)
