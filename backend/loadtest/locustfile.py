import os
from itertools import count
from threading import Lock

from locust import HttpUser, between, task
from locust.exception import StopUser

PASSWORD = os.environ.get("QSERVE_LOAD_PASSWORD", "")


class QServeLoadUser(HttpUser):
    wait_time = between(0.2, 1.0)
    host = os.environ.get("QSERVE_LOAD_HOST", "http://127.0.0.1:8000")
    indexes = count()
    indexes_lock = Lock()

    def on_start(self) -> None:
        if not PASSWORD:
            raise RuntimeError("QSERVE_LOAD_PASSWORD is required")
        with self.indexes_lock:
            index = next(self.indexes) % 120
        self.site_index = index // 30
        self.user_index = index % 30
        self.username = f"load-s{self.site_index}-u{self.user_index}"
        self.device_id = f"load-device-{self.site_index}-{self.user_index}"
        if not self.authenticate():
            raise StopUser()

    def authenticate(self) -> bool:
        with self.client.post(
            "/api/auth/login",
            json={
                "username": self.username,
                "password": PASSWORD,
                "device_id": self.device_id,
            },
            catch_response=True,
            name="login",
        ) as response:
            if response.status_code != 200:
                response.failure(f"Login returned {response.status_code}")
                return False
            payload = response.json()
            self.token = payload["access_token"]
            self.refresh_token = payload["refresh_token"]
            self.site_id = next(
                role["site_id"] for role in payload["user"]["roles"] if role["site_id"]
            )
            response.success()
            return True

    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    @task(5)
    def dashboard(self) -> None:
        with self.client.get(
            "/api/dashboard",
            params={"site_id": self.site_id, "limit": 100},
            headers=self.headers(),
            catch_response=True,
            name="dashboard",
        ) as response:
            if response.status_code != 200:
                response.failure(f"Dashboard returned {response.status_code}")

    @task(3)
    def protocols(self) -> None:
        with self.client.get(
            "/api/protocols",
            params={"site_id": self.site_id},
            headers=self.headers(),
            catch_response=True,
            name="protocols",
        ) as response:
            if response.status_code != 200:
                response.failure(f"Protocols returned {response.status_code}")

    @task(2)
    def assets(self) -> None:
        with self.client.get(
            "/api/assets",
            params={"site_id": self.site_id},
            headers=self.headers(),
            catch_response=True,
            name="assets",
        ) as response:
            if response.status_code != 200:
                response.failure(f"Assets returned {response.status_code}")

    @task(2)
    def search(self) -> None:
        with self.client.get(
            "/api/search",
            params={"q": "LOAD", "site_id": self.site_id},
            headers=self.headers(),
            catch_response=True,
            name="search",
        ) as response:
            if response.status_code != 200:
                response.failure(f"Search returned {response.status_code}")

    @task(1)
    def refresh(self) -> None:
        with self.client.post(
            "/api/auth/refresh",
            json={"refresh_token": self.refresh_token, "device_id": self.device_id},
            catch_response=True,
            name="refresh",
        ) as response:
            if response.status_code != 200:
                response.failure(f"Refresh returned {response.status_code}")
                return
            payload = response.json()
            self.token = payload["access_token"]
            self.refresh_token = payload["refresh_token"]
