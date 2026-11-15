"""MySQL-backed identities, roles and meeting grants for the Agent API."""

import re
import time

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerificationError

from .mysql_tasks import MySQLTaskConnection

ISSUER = "conferenceassistant"
AUDIENCE = "conferenceassistant-api"
PERMISSIONS = {"meetings:ask", "meetings:list", "meetings:all", "materials:write", "tasks:read", "auth:manage"}
DEFAULT_ROLES = {
    "admin": PERMISSIONS,
    "operator": PERMISSIONS - {"auth:manage"},
    "reader": {"meetings:ask"},
}
SCHEMA = (
    """CREATE TABLE IF NOT EXISTS auth_roles (
       role_name VARCHAR(64) PRIMARY KEY
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin""",
    """CREATE TABLE IF NOT EXISTS auth_role_permissions (
       role_name VARCHAR(64) NOT NULL, permission VARCHAR(64) NOT NULL,
       PRIMARY KEY(role_name,permission), FOREIGN KEY(role_name) REFERENCES auth_roles(role_name)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin""",
    """CREATE TABLE IF NOT EXISTS auth_users (
       username VARCHAR(64) PRIMARY KEY, password_hash VARCHAR(255) NOT NULL,
       enabled BOOLEAN NOT NULL DEFAULT TRUE, token_version BIGINT NOT NULL DEFAULT 1
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin""",
    """CREATE TABLE IF NOT EXISTS auth_user_roles (
       username VARCHAR(64) NOT NULL, role_name VARCHAR(64) NOT NULL,
       PRIMARY KEY(username,role_name), FOREIGN KEY(username) REFERENCES auth_users(username),
       FOREIGN KEY(role_name) REFERENCES auth_roles(role_name)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin""",
    """CREATE TABLE IF NOT EXISTS auth_meeting_grants (
       username VARCHAR(64) NOT NULL, meeting_id VARCHAR(200) NOT NULL,
       PRIMARY KEY(username,meeting_id), FOREIGN KEY(username) REFERENCES auth_users(username)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin""",
)


class AuthStore:
    def __init__(self, dsn, secret, *, ttl=900):
        if len(secret.encode()) < 32:
            raise ValueError("JWT secret must contain at least 32 bytes")
        if not 1 <= ttl <= 3600:
            raise ValueError("JWT lifetime must be between 1 and 3600 seconds")
        self.dsn, self.secret, self.ttl = dsn, secret, ttl
        self.hasher = PasswordHasher()
        self.dummy_hash = self.hasher.hash("dummy password for missing accounts")
        with MySQLTaskConnection(dsn) as db:
            for sql in SCHEMA:
                db.execute(sql)
            db.begin_write()
            for role, permissions in DEFAULT_ROLES.items():
                if not db.execute("SELECT role_name FROM auth_roles WHERE role_name=?", (role,)).fetchone():
                    db.execute("INSERT INTO auth_roles VALUES (?)", (role,))
                    db.executemany("INSERT INTO auth_role_permissions VALUES (?,?)",
                                   [(role, permission) for permission in sorted(permissions)])

    @staticmethod
    def _name(value):
        if not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,63}", value):
            raise ValueError("account and role names must use lowercase ASCII letters, digits, dots, dashes or underscores")
        return value

    def set_role(self, role, permissions):
        role = self._name(role)
        if role in DEFAULT_ROLES or not permissions or not set(permissions) <= PERMISSIONS:
            raise ValueError("use a custom role name and valid permissions")
        with MySQLTaskConnection(self.dsn) as db:
            db.begin_write()
            db.execute("INSERT INTO auth_roles VALUES (?) ON DUPLICATE KEY UPDATE role_name=auth_roles.role_name", (role,))
            db.execute("DELETE FROM auth_role_permissions WHERE role_name=?", (role,))
            db.executemany("INSERT INTO auth_role_permissions VALUES (?,?)",
                           [(role, permission) for permission in sorted(set(permissions))])

    def set_user(self, username, password, roles, meetings):
        username = self._name(username)
        if not 12 <= len(password) <= 256 or not roles:
            raise ValueError("use a password of 12–256 characters and at least one role")
        if any(not meeting.strip() or len(meeting) > 200 for meeting in meetings):
            raise ValueError("invalid meeting ID")
        password_hash = self.hasher.hash(password)
        with MySQLTaskConnection(self.dsn) as db:
            db.begin_write()
            for role in set(roles):
                if not db.execute("SELECT role_name FROM auth_roles WHERE role_name=?", (role,)).fetchone():
                    raise ValueError("unknown role")
            db.execute("""INSERT INTO auth_users(username,password_hash) VALUES (?,?)
                          ON DUPLICATE KEY UPDATE password_hash=?, enabled=TRUE,
                          token_version=token_version+1""", (username, password_hash, password_hash))
            db.execute("DELETE FROM auth_user_roles WHERE username=?", (username,))
            db.execute("DELETE FROM auth_meeting_grants WHERE username=?", (username,))
            db.executemany("INSERT INTO auth_user_roles VALUES (?,?)",
                           [(username, role) for role in sorted(set(roles))])
            if meetings:
                db.executemany("INSERT INTO auth_meeting_grants VALUES (?,?)",
                               [(username, meeting) for meeting in sorted(set(meetings))])

    def disable(self, username):
        with MySQLTaskConnection(self.dsn) as db:
            result = db.execute("UPDATE auth_users SET enabled=FALSE,token_version=token_version+1 WHERE username=?",
                                (self._name(username),))
            if not result.rowcount:
                raise ValueError("unknown user")

    def list_users(self):
        with MySQLTaskConnection(self.dsn) as db:
            return db.execute("SELECT username,enabled FROM auth_users ORDER BY username").fetchall()

    def list_roles(self):
        with MySQLTaskConnection(self.dsn) as db:
            roles = {row[0]: [] for row in db.execute("SELECT role_name FROM auth_roles ORDER BY role_name")}
            for row in db.execute("SELECT role_name,permission FROM auth_role_permissions ORDER BY permission"):
                roles[row["role_name"]].append(row["permission"])
            return roles

    def login(self, username, password):
        with MySQLTaskConnection(self.dsn) as db:
            user = db.execute("SELECT * FROM auth_users WHERE username=?", (username,)).fetchone()
        try:
            self.hasher.verify(user["password_hash"] if user else self.dummy_hash, password)
        except VerificationError:
            return None
        if not user or not user["enabled"]:
            return None
        now = int(time.time())
        return jwt.encode({"sub": user["username"], "iss": ISSUER, "aud": AUDIENCE,
                           "iat": now, "exp": now + self.ttl, "ver": user["token_version"]},
                          self.secret, algorithm="HS256")

    def authenticate(self, token):
        try:
            claims = jwt.decode(token, self.secret, algorithms=["HS256"], issuer=ISSUER, audience=AUDIENCE,
                                options={"require": ["sub", "iss", "aud", "iat", "exp", "ver"]})
        except jwt.InvalidTokenError:
            return None
        username = claims["sub"]
        with MySQLTaskConnection(self.dsn) as db:
            # One consistent snapshot for the identity, permissions and meeting scope.
            db.connection.begin()
            user = db.execute("SELECT enabled,token_version FROM auth_users WHERE username=?", (username,)).fetchone()
            if not user or not user["enabled"] or user["token_version"] != claims["ver"]:
                return None
            permissions = frozenset(row[0] for row in db.execute(
                """SELECT p.permission FROM auth_user_roles r JOIN auth_role_permissions p USING(role_name)
                   WHERE r.username=?""", (username,),
            ))
            meetings = None if "meetings:all" in permissions else frozenset(row[0] for row in db.execute(
                "SELECT meeting_id FROM auth_meeting_grants WHERE username=?", (username,),
            ))
            return username, permissions, meetings

    def logout(self, username):
        with MySQLTaskConnection(self.dsn) as db:
            db.execute("UPDATE auth_users SET token_version=token_version+1 WHERE username=?", (username,))
