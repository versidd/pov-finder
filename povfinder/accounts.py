"""Server mode accounts: friends, single-use invite links and login sessions.
Only SHA-256 hashes of invite codes and session tokens are written to disk."""
import contextlib
import hashlib
import os
import secrets
import threading
import time

from .util import read_json, write_json


def _hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


class Accounts:
    def __init__(self, base_dir):
        self.path = os.path.join(base_dir, "accounts.json")
        self._lock = threading.RLock()
        self._mtime = None
        self.users, self.invites, self.sessions = {}, {}, {}
        self._refresh()

    def _refresh(self):
        """Reload if another process (e.g. `run.py --new-admin-link`) changed the file."""
        try:
            mtime = os.path.getmtime(self.path)
        except OSError:
            mtime = None
        if mtime == self._mtime:
            return
        data = read_json(self.path, {})
        self.users = data.get("users") or {}        # uid -> {name, admin, created, disabled}
        self.invites = data.get("invites") or {}    # invite id -> {hash, name, admin, uid, created}
        self.sessions = data.get("sessions") or {}  # token hash -> {uid, created}
        self._mtime = mtime

    def _save(self):
        write_json(self.path, {"users": self.users, "invites": self.invites, "sessions": self.sessions},
                   pretty=True)
        self._mtime = os.path.getmtime(self.path)

    @contextlib.contextmanager
    def _locked(self):
        """Lock, then start from the latest file contents."""
        with self._lock:
            self._refresh()
            yield

    def has_admin(self):
        with self._locked():
            return any(u["admin"] and not u.get("disabled") for u in self.users.values())

    def create_invite(self, name, admin=False, uid=None):
        """Returns (code, invite_id). `uid` makes it a new login link for an existing friend."""
        code = secrets.token_urlsafe(24)
        invite_id = secrets.token_hex(6)
        with self._locked():
            if uid:
                if uid not in self.users:
                    raise ValueError("unknown friend")
                name, admin = self.users[uid]["name"], self.users[uid]["admin"]
            self.invites[invite_id] = {"hash": _hash(code), "name": (name or "friend").strip()[:40],
                                       "admin": bool(admin), "uid": uid, "created": int(time.time())}
            self._save()
        return code, invite_id

    def redeem(self, code):
        """Use an invite once. Returns (uid, session_token) or None."""
        h = _hash(code or "")
        with self._locked():
            invite_id = next((i for i, inv in self.invites.items() if secrets.compare_digest(inv["hash"], h)), None)
            if not invite_id:
                return None
            inv = self.invites.pop(invite_id)
            uid = inv.get("uid")
            if uid and (uid not in self.users or self.users[uid].get("disabled")):
                self._save()
                return None
            if not uid:
                uid = secrets.token_hex(8)
                self.users[uid] = {"name": inv["name"], "admin": inv["admin"],
                                   "created": int(time.time()), "disabled": False}
            token = secrets.token_urlsafe(32)
            self.sessions[_hash(token)] = {"uid": uid, "created": int(time.time())}
            self._save()
            return uid, token

    def user_for(self, token):
        """(uid, user) for a session cookie value, or (None, None)."""
        if not token:
            return None, None
        with self._locked():
            s = self.sessions.get(_hash(token))
            user = self.users.get(s["uid"]) if s else None
            if not user or user.get("disabled"):
                return None, None
            return s["uid"], dict(user)

    def logout(self, token):
        with self._locked():
            if self.sessions.pop(_hash(token or ""), None):
                self._save()

    def revoke_user(self, uid):
        with self._locked():
            user = self.users.get(uid)
            if not user:
                raise ValueError("unknown friend")
            if user["admin"] and sum(1 for u in self.users.values() if u["admin"] and not u.get("disabled")) <= 1:
                raise ValueError("You can't remove the last admin.")
            user["disabled"] = True
            self.sessions = {h: s for h, s in self.sessions.items() if s["uid"] != uid}
            self.invites = {i: inv for i, inv in self.invites.items() if inv.get("uid") != uid}
            self._save()

    def restore_user(self, uid):
        with self._locked():
            if uid not in self.users:
                raise ValueError("unknown friend")
            self.users[uid]["disabled"] = False
            self._save()

    def revoke_invite(self, invite_id):
        with self._locked():
            if self.invites.pop(invite_id, None) is not None:
                self._save()

    def overview(self):
        with self._locked():
            logins = {}
            for s in self.sessions.values():
                logins[s["uid"]] = logins.get(s["uid"], 0) + 1
            users = [dict(u, uid=uid, devices=logins.get(uid, 0)) for uid, u in self.users.items()]
            invites = [{"id": i, "name": inv["name"], "admin": inv["admin"], "for_existing": bool(inv.get("uid")),
                        "created": inv["created"]} for i, inv in self.invites.items()]
        return {"users": sorted(users, key=lambda u: u["created"]),
                "invites": sorted(invites, key=lambda i: i["created"])}
