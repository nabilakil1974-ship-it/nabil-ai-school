"""The codes service with a FAKE OpenRouter and a temporary database, for end-to-end tests of the platform's wallet.
python tests/fake_codes_server.py PORT  — admin token «adm», wallet secret «srv», wallet on. No money, no network."""
import os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cryptography.fernet import Fernet

os.environ.update({"NABIL_ADMIN_TOKEN": "adm", "NABIL_WALLET": "on", "NABIL_WALLET_SECRET": "srv", "OPENROUTER_MANAGEMENT_KEY": "mgmt",
                   "NABIL_SECRET_ENCRYPTION_KEY": Fernet.generate_key().decode()})
import accounts, auth_routes, main, openrouter_student_keys as K  # noqa: E402
from test_student_codes import FakeOR  # noqa: E402
import uvicorn  # noqa: E402

auth_routes.ADMIN_TOKEN = "adm"
auth_routes.use_store(accounts.Store("sqlite:///" + tempfile.mktemp(suffix=".db")))
K._openrouter = FakeOR()
uvicorn.run(main.app, host="127.0.0.1", port=int(sys.argv[1]), log_level="warning")
