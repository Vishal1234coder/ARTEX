"""File-backed Fernet-encrypted keyring backend for headless Daytona Linux environments."""

import json
import os
from pathlib import Path
from cryptography.fernet import Fernet
from keyring.backend import KeyringBackend
from keyring.errors import PasswordDeleteError


class LocalFileKeyring(KeyringBackend):
    priority = 10

    def _base_dir(self) -> Path:
        cfg_home = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
        d = Path(cfg_home) / "colab-cli"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _fernet(self) -> Fernet:
        key_path = self._base_dir() / ".keyring.key"
        if not key_path.is_file():
            key = Fernet.generate_key()
            fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                os.write(fd, key)
            finally:
                os.close(fd)
        else:
            key = key_path.read_bytes().strip()
        return Fernet(key)

    def _store_path(self) -> Path:
        return self._base_dir() / "keyring.enc"

    def _load(self) -> dict:
        p = self._store_path()
        if not p.is_file():
            return {}
        data = self._fernet().decrypt(p.read_bytes())
        return json.loads(data.decode("utf-8"))

    def _save(self, store: dict) -> None:
        p = self._store_path()
        token = self._fernet().encrypt(json.dumps(store).encode("utf-8"))
        tmp = p.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, token)
        finally:
            os.close(fd)
        tmp.replace(p)

    def get_password(self, service: str, username: str):
        return self._load().get(f"{service}\0{username}")

    def set_password(self, service: str, username: str, password: str) -> None:
        store = self._load()
        store[f"{service}\0{username}"] = password
        self._save(store)

    def delete_password(self, service: str, username: str) -> None:
        store = self._load()
        k = f"{service}\0{username}"
        if k not in store:
            raise PasswordDeleteError("Password not found")
        del store[k]
        self._save(store)
