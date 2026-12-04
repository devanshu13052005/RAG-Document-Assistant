-- DEV/DEMO ONLY: the five demo users, all with the password from SEED_DEV_PASSWORD.
-- Run with: SEED_DEV_PASSWORD=... python -m app.seed users
-- The runner refuses to run without the variable, so no password lives in the repo.
-- %(dev_password)s is bound by the runner as a query parameter. Idempotent.

INSERT INTO users (username, display_name, password_hash, role, must_change_password)
SELECT v.username, v.display_name, crypt(%(dev_password)s, gen_salt('bf', 12)), v.role, false
FROM (VALUES
    ('admin',      'Project Admin',                       'admin'),
    ('headoffice', 'Chief Engineer (Head Office)',        'head_office'),
    ('eng_pkg1',   'Ramesh Sharma (PKG-1 Engineer)',      'engineer'),
    ('eng_pkg2',   'Priya Verma (PKG-2 Engineer)',        'engineer'),
    ('eng_pkg12',  'Amit Patel (PKG-1 & PKG-2 Engineer)', 'engineer')
) AS v(username, display_name, role)
ON CONFLICT (username) DO NOTHING;

INSERT INTO user_packages (user_id, package_code, granted_by)
SELECT u.id, v.package_code, (SELECT id FROM users WHERE username = 'admin')
FROM (VALUES
    ('eng_pkg1',  'PKG-1'),
    ('eng_pkg2',  'PKG-2'),
    ('eng_pkg12', 'PKG-1'),
    ('eng_pkg12', 'PKG-2')
) AS v(username, package_code)
JOIN users u ON u.username = v.username
ON CONFLICT (user_id, package_code) DO NOTHING;
