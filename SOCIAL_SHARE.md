# Social Media Share

Dealers share any car from their inventory on **Facebook**, **Instagram** and **WhatsApp** in a few clicks.
The DMS builds the post itself: one car photo, brand and model, variant, colour, km driven, the dealership's
name and contact, and a caption the dealer can edit.

## For dealers

1. **Dealer panel → Social Media**: connect your accounts once.
   - **Facebook**: click *Connect*, sign in on Facebook's own page and allow access to your Page.
     If you manage several Pages, choose the one to post to.
   - **Instagram**: needs an Instagram **Business or Creator** account linked to that Facebook Page.
     It connects together with Facebook.
   - **WhatsApp**: enter your WhatsApp Business number. It is shown as the contact on your posts.
2. **Inventory**: click the blue-pink **Share** button on a car (or *Share on Social Media* on the car's page).
3. Check the preview (Facebook, Instagram and WhatsApp sizes), edit the caption, and choose whether to
   show the price.
4. Tick Facebook and/or Instagram and click **Publish now**. Each platform shows its own result with a
   link to the post. Or click **Share on WhatsApp**.

**Your own page (works without the Meta app).** On the Facebook and Instagram cards, under *Your Facebook
Page* / *Your Instagram profile*, enter the Page username, Page ID or link (`cityautos`, `100012345678`,
`facebook.com/cityautos`) or the Instagram username or link (`@cityautos`, `instagram.com/cityautos`).
The Share page then shows **Open my Facebook** / **Open my Instagram**: one click downloads the picture in
that platform's size, copies the caption, and opens your page in a new tab, where you create the post,
attach the picture and paste the caption. The history records it as *Opened your page*. Only facebook.com
and instagram.com addresses are accepted.

Each platform shows one of three states: **Connected**, **Not Connected** or **Reconnect Required**.
*Reconnect Required* appears when Facebook access expires, is removed, or the password was changed.
Click *Reconnect* to fix it. *Check connections* tests every account on demand.

**History**: *Social Media → Full history* lists every share with its date, car ID, platform, account,
status and a link to the post.

## Setup (site owner, once)

Facebook and Instagram use Meta's official Graph API with Facebook Login (OAuth). You need a Meta app:

1. Go to <https://developers.facebook.com> → **My Apps → Create App**. Choose the type **Business**.
2. Add the **Facebook Login for Business** product. Under its settings, add this as a
   **Valid OAuth Redirect URI**:
   `https://YOUR-DMS-ADDRESS/dealer/social/oauth/callback`
   (the exact address is also shown on the Social Media page while Meta is not set up).
3. Request these permissions: `pages_show_list`, `pages_read_engagement`, `pages_manage_posts`,
   `business_management`, `instagram_basic`, `instagram_content_publish`.
   You can test them straight away with your own accounts (app roles: Admin / Developer / Tester).
   Before other dealers can use them, Meta must approve them through **App Review**, and the
   business must be verified.
4. Copy **App ID** and **App Secret** (App settings → Basic) into `.env`:

   ```
   META_APP_ID=1234567890
   META_APP_SECRET=abcdef...
   APP_URL=https://dms.yourdomain.com
   ```

5. Restart the DMS.

### Settings (.env)

| Setting | Default | Meaning |
|---|---|---|
| `META_APP_ID`, `META_APP_SECRET` | empty | Your Meta app. Without them only WhatsApp sharing is available. |
| `APP_URL` | `http://localhost:5000` | Builds the OAuth redirect address. **Instagram needs a public `https://` address**, because Instagram downloads the picture from the DMS. |
| `META_GRAPH_VERSION` | `v21.0` | Graph API version. |
| `SOCIAL_TOKEN_KEY` | derived from `SECRET_KEY` | Key that encrypts the stored access tokens. If it (or `SECRET_KEY`) changes, dealers must reconnect. |
| `SOCIAL_SHARE_ENABLED` | `True` | `False` hides the Share buttons and the Social Media page. |

Run `pip install -r requirements.txt` once; the feature needs the `cryptography` package.

## How it works

| Platform | How it publishes | Picture size |
|---|---|---|
| Facebook Page | `POST /{page-id}/photos` with the Page token. The picture is uploaded directly. | 1200 × 630 |
| Instagram | Instagram's two steps: `POST /{ig-user-id}/media` (public picture URL + caption), wait until the status is `FINISHED`, then `POST /{ig-user-id}/media_publish`. The picture is saved for a moment in `static/social_public/` under a random name and deleted straight after. | 1080 × 1350 (4:5) |
| WhatsApp | WhatsApp has **no API to post to Status, groups or contacts in bulk**. On a phone, the share menu opens with the picture and caption attached. On a computer, the picture is downloaded and WhatsApp opens with the caption ready. The dealer chooses the chats. | 1080 × 1080 |

- **Security**: passwords are never seen. Tokens are stored encrypted (Fernet) in `social_accounts` and
  sent with `appsecret_proof`. Disconnecting deletes them. OAuth uses a one-time `state` value, and
  every form or button on these pages carries a CSRF token.
- **Token expiry**: Page tokens made from a long-lived login do not expire. They stop working only when
  access is removed or the password is changed. Graph errors 190/102, or permission errors 10/200,
  switch the account to *Reconnect Required*.
- **No duplicates**: the same car, platform, caption and picture is published only once. The key is
  stored as unique before the API call, so double clicks or two tabs cannot post twice. Change the
  caption to post the car again. A failed attempt can be retried.
- **Instagram limits**: a caption can have at most 2,200 characters and 30 hashtags (checked before
  publishing). Meta also limits each account to about 50 API posts per 24 hours.

## Data

Three new tables, created automatically on start-up. No existing table is changed:

- `social_accounts`: one row per dealer and platform (Page / Instagram / WhatsApp number, encrypted
  token, status).
- `social_profile_links`: the dealer's own Facebook Page / Instagram profile address (typed in, no token).
- `social_posts`: the history (car ID, car title, platform, account, status, error, post ID and link,
  date). `vehicle_id` is a plain number, not a foreign key, so deleting a car works as before and its
  history is kept.

Code: `social/` (routes, service, Meta API client, post builder, token encryption),
`templates/social/`, `static/css/social.css`, tests in `test_social_share.py`.
