-- 0002: users, roles, packages, refresh tokens

CREATE TABLE packages (
    code        text PRIMARY KEY CHECK (code ~ '^[A-Z0-9-]{1,32}$'),
    name        text NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE users (
    id                    bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    username              citext NOT NULL UNIQUE CHECK (length(username) BETWEEN 3 AND 64),
    display_name          text NOT NULL,
    password_hash         text NOT NULL,              -- bcrypt ($2a$/$2b$), cost >= 12
    role                  text NOT NULL CHECK (role IN ('admin', 'head_office', 'engineer')),
    is_active             boolean NOT NULL DEFAULT true,
    must_change_password  boolean NOT NULL DEFAULT false,
    -- Bumped on password/role/package change or forced logout; access tokens carry it,
    -- so a stale token is rejected on the next request.
    token_version         integer NOT NULL DEFAULT 0,
    last_login_at         timestamptz,
    created_at            timestamptz NOT NULL DEFAULT now(),
    updated_at            timestamptz NOT NULL DEFAULT now()
);

CREATE TRIGGER users_set_updated_at
    BEFORE UPDATE ON users
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- Which packages an engineer may see. Admin/head_office see everything regardless.
CREATE TABLE user_packages (
    user_id       bigint NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    package_code  text   NOT NULL REFERENCES packages(code) ON DELETE RESTRICT,
    granted_by    bigint REFERENCES users(id) ON DELETE SET NULL,
    granted_at    timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, package_code)
);

CREATE INDEX user_packages_package_idx ON user_packages(package_code);

-- Opaque refresh tokens; only a SHA-256 hash is stored. Rotated on every refresh.
CREATE TABLE refresh_tokens (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id      bigint NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    token_hash   bytea  NOT NULL UNIQUE CHECK (length(token_hash) = 32),
    expires_at   timestamptz NOT NULL,
    revoked_at   timestamptz,
    replaced_by  bigint REFERENCES refresh_tokens(id) ON DELETE SET NULL,
    user_agent   text,
    ip           inet,
    created_at   timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX refresh_tokens_user_idx ON refresh_tokens(user_id) WHERE revoked_at IS NULL;
