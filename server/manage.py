"""
Set up or change the dashboard login. Run on the Pi from the server folder:

    .venv/bin/python manage.py setup      create the login (username, password, authenticator app)
    .venv/bin/python manage.py password   change the password
    .venv/bin/python manage.py 2fa        connect a new authenticator app (e.g. a new phone)

Changing the password or the authenticator signs out every browser.
"""
import getpass
import secrets
import sys

import auth


def ask_password():
    while True:
        p1 = getpass.getpass("New password (12+ characters): ")
        if len(p1) < 12:
            print("  Too short. Use at least 12 characters; a few random words work well.")
            continue
        if p1 != getpass.getpass("Same password again: "):
            print("  They didn't match, try again.")
            continue
        return p1


def show_totp(username, secret):
    uri = auth.otpauth_uri(username, secret)
    print("\nScan this with your authenticator app (Google Authenticator, 1Password, Authy, Microsoft Authenticator…):\n")
    try:
        import qrcode
        qr = qrcode.QRCode(border=2)
        qr.add_data(uri)
        qr.print_ascii(invert=True)
    except ImportError:
        print("  (install the 'qrcode' package to see a QR code here)")
    print(f"\nOr enter this key by hand:  {' '.join(secret[i:i + 4] for i in range(0, len(secret), 4))}")


def confirm_totp(secret):
    for _ in range(3):
        code = input("\nType the 6-digit code your app shows now: ").strip()
        if auth.check_totp(secret, code):
            print("  ✓ Authenticator connected")
            return True
        print("  ✗ That code didn't match. Check your phone's clock is set automatically, then try the next code.")
    return False


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    data = auth.load()

    if cmd == "setup":
        if data and input("A login already exists. Replace it? [y/N] ").strip().lower() != "y":
            return
        username = input("Username [amay]: ").strip() or "amay"
        password = ask_password()
        secret = auth.new_totp_secret()
        show_totp(username, secret)
        if not confirm_totp(secret):
            sys.exit("Nothing was saved. Run setup again.")
        auth.save({"username": username, "password_hash": auth.hash_password(password),
                   "totp_secret": secret, "secret_key": secrets.token_hex(32), "session_version": 1})
        print(f"\n✓ Saved to {auth.AUTH_PATH}. Restart the dashboard: sudo systemctl restart pi-dashboard")
    elif cmd in ("password", "2fa"):
        if not data:
            sys.exit("No login yet. Run: python manage.py setup")
        if cmd == "password":
            data["password_hash"] = auth.hash_password(ask_password())
        else:
            secret = auth.new_totp_secret()
            show_totp(data["username"], secret)
            if not confirm_totp(secret):
                sys.exit("Nothing was changed.")
            data["totp_secret"] = secret
        data["session_version"] = data.get("session_version", 1) + 1
        auth.save(data)
        print("✓ Saved. Every browser has been signed out. Restart: sudo systemctl restart pi-dashboard")
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
