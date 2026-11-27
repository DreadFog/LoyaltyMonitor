# LoyaltyMonitor

A Dockerized web application for managing digital loyalty cards for small shops (pizzerias, cafés, etc.).

## Features

- **Owner dashboard** — register customers, scan their QR code, add/subtract points per action, and cash out rewards.
- **Configurable loyalty rules** — all actions and rewards are defined in a single JSON file; no code changes needed.
- **Three digital wallets** — Google Wallet, Apple Wallet (.pkpass), and Samsung Wallet. Each card shows the live points balance and a human-readable status (e.g. *"3 pizza(s) left!"*).
- **Mobile / Desktop UI mode** — the admin can toggle between compact desktop and touch-friendly mobile layouts with one click.
- **Secure by default** — CSRF protection, bcrypt password hashing, session authentication via Flask-Login.

---

## Quick Start

```bash
# 1. Copy and edit the environment file
cp .env.example .env
# Edit .env: set SECRET_KEY, ADMIN_PASSWORD, and any wallet credentials

# 2. Build and run
docker compose up --build
```

Open **http://localhost:5000** and log in with the credentials from `.env`.
The Home Screen web-app icon is the 400×400 PNG named `icon.png` beside the
loyalty configuration file; it is publicly accessible so devices can display it.

---

## Loyalty Configuration

Edit `config/pizzeria.json` (or point `LOYALTY_CONFIG_PATH` to another file):

```jsonc
{
  "program_name": "Pizzeria Loyalty",
  "business_phone": "+33 1 23 45 67 89",
  "business_website": "https://example.com/menu",
  "apple_wallet_member_label": "BON APPÉTIT!",
  "apple_wallet_colors": {
    "background_color": "rgb(24, 24, 24)",
    "foreground_color": "rgb(255, 255, 255)",
    "label_color": "rgb(255, 125, 0)"
  },
  "apple_wallet_images": {
    "icon": "icon.png",
    "logo": "icon.png",
    "strip": "strip_pizza_way.png"
  },
   "phone_number_default_extension": "+33",
   "phone_number_group_size": 2,
  "actions": [
    { "id": "medium_pizza", "name": "Medium Pizza", "points": 1, "icon": "🍕" }
  ],
  "rewards": [
    {
      "id": "free_pizza",
      "name": "Free Pizza",
      "points_required": 10,
      "status_template": "{remaining} pizza(s) left!"
    }
  ]
}
```

`{remaining}` in `status_template` is replaced with `points_required − current_points`.
`phone_number_default_extension` is added when a phone number is entered without an international prefix.
`phone_number_group_size` controls how customer phone digits are grouped for display and defaults to `2`.
`business_phone` and `business_website` are optional contact details on the back of
Apple passes. Use a phone number, preferably with its international prefix, and
the full HTTP(S) menu URL. Leave either empty to omit it. Wallet detects them as
links; contact changes follow the same update and QR snapshot behavior as colors.
`apple_wallet_member_label` sets the label for the customer's name on Apple
passes and defaults to `Member`. Changes follow the same update and QR snapshot
behavior as colors.
`apple_wallet_colors` optionally sets the Apple pass background, text, and label colors
as `rgb(r, g, b)` values from 0 to 255. Omitted colors keep their original defaults.
These settings do not affect Google Wallet. Color changes appear on newly generated
passes and on existing update-enabled passes when they next receive an update;
changing the configuration alone does not trigger an update. Existing QR links
remain snapshots and must be regenerated to include new colors.
`apple_wallet_images` optionally specifies PNG paths for the required icon and
the pass-face logo and strip. Relative paths are resolved from the directory
containing the loyalty JSON file. The icon must be square; if not configured,
the app uses `app/wallet_data/icon.png` as before. The strip is center-cropped
to fit the Wallet layout and appears behind the primary field. Asset changes
follow the same update and QR snapshot behavior as color changes.

---

## Wallet Setup

### Google Wallet
1. Create an Issuer account at [pay.google.com/business/console](https://pay.google.com/business/console).
2. Enable the **Google Wallet API** in Google Cloud Console.
3. Create a service account, grant it the *Google Wallet Object Issuer* role, and download the JSON key.
4. Set in `.env`:
   ```
   GOOGLE_WALLET_ISSUER_ID=3388000000012345678
   GOOGLE_WALLET_CLASS_SUFFIX=loyalty_card
   GOOGLE_SERVICE_ACCOUNT_FILE=/app/wallet_data/google-service-account.json
   ```
5. Place the JSON key in `wallet_data/` (bind-mounted into the container).
6. On first use, call `GoogleWalletService.create_loyalty_class()` once (can be done from a Flask shell).

### Apple Wallet
1. Enrol in the **Apple Developer Program**.
2. Create a *Pass Type ID* (`pass.com.yourcompany.loyalty`).
3. Generate a pass certificate, export as `.p12`, and convert:
   ```bash
   openssl pkcs12 -in cert.p12 -nokeys -clcerts -out wallet_data/apple-cert.pem
   openssl pkcs12 -in cert.p12 -nocerts -nodes  -out wallet_data/apple-key.pem
   ```
4. Download the [WWDR G4 certificate](https://www.apple.com/certificateauthority/) and convert to PEM.
5. Configure a square icon and optional logo and strip PNGs with `apple_wallet_images`
   as described above. The app generates Apple Wallet image sizes from them.
   Without a configured icon, the app uses `app/wallet_data/icon.png`.
6. Set in `.env`:
   ```
   APPLE_PASS_TYPE_ID=pass.com.yourcompany.loyalty
   APPLE_TEAM_ID=ABCDE12345
   APPLE_CERT_PEM=/app/wallet_data/apple-cert.pem
   APPLE_KEY_PEM=/app/wallet_data/apple-key.pem
   APPLE_WWDR_PEM=/app/wallet_data/apple-wwdr.pem
   ```
7. Set `APP_BASE_URL` to the app's public HTTPS URL, reachable by customers and Apple Wallet. The Apple Wallet button displays a QR code for a French landing page with instructions and a pass download button. Its randomly generated link is valid for 24 hours; anyone with the link can download that customer's pass until it expires.
8. Run all Compose services, including `apple-wallet-worker`, using `docker compose up -d --build`. The worker sends Apple Wallet update notifications through production APNs using the pass certificate and retries delivery failures. Its logs are available with `docker compose logs apple-wallet-worker`.

Passes issued before update support was added must be generated and added again.
Existing QR links contain a snapshot, so generate a new link after upgrading.
Changes to points, redemptions, and the customer name trigger updates. Delivery
is asynchronous and depends on APNs and the device being online.

### Samsung Wallet
1. Apply for the [Samsung Wallet Partner Programme](https://developer.samsung.com/wallet).
2. Create a loyalty card type in the Partner Portal.
3. Set in `.env`:
   ```
   SAMSUNG_SERVICE_ID=your-service-id
   SAMSUNG_API_KEY=your-api-key
   SAMSUNG_CARD_TYPE_ID=your-card-type-id
   ```

Wallet providers are **optional** — the app runs normally without credentials.
Buttons are hidden until the required settings are present; credentials and
provider connectivity are validated when the button is used.

---

## Owner Workflow

1. **Register** — go to *Register* and optionally enter name / email.  
   The app generates a unique UUID and QR code for the customer.
2. **Show card** — on the customer detail page, tap *Add to [Wallet]* so the customer can save their card.
3. **Next visit** — tap *Scan*, point the camera at the customer's wallet card QR code.  
   The customer detail page opens automatically.
4. **Add points** — tap **+** next to each purchased item; tap **−** to undo.
5. **Cash out** — when the customer has enough points the *Cash Out* button appears. Tap it to redeem.

---

## Project Structure

```
LoyaltyMonitor/
├── app/
│   ├── __init__.py          # Flask application factory
│   ├── extensions.py        # SQLAlchemy, LoginManager, CSRF
│   ├── models.py            # Admin, Customer, WalletCard, PointTransaction
│   ├── loyalty.py           # Config loader + status-message helpers
│   ├── routes/
│   │   ├── auth.py          # /login, /logout
│   │   ├── admin.py         # /admin/settings, toggle-display, change-password
│   │   ├── customer.py      # /customers/, /customers/<id>, add-points, cashout, qr
│   │   └── wallet.py        # /wallet/google|apple|samsung/<customer_id>
│   ├── wallet/
│   │   ├── google_wallet.py
│   │   ├── apple_wallet.py
│   │   └── samsung_wallet.py
│   ├── templates/
│   └── static/
├── config/
│   └── pizzeria.json        # Loyalty configuration (swap for your own)
├── docker-compose.yml
├── Dockerfile
├── entrypoint.sh
├── requirements.txt
└── .env.example
```
