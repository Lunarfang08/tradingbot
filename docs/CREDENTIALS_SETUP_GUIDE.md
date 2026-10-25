# Simple Guide: Create Your Accounts & Keys  
**(For non-technical people — no coding)**

You only need to **sign up**, **click buttons**, and **save a few passwords/codes** in a private note on your phone.

**Tip:** Open Notes on your phone and make a note called **Trading Bot Secrets**.  
Write everything there. Do **not** post these in WhatsApp groups or social media.

---

# Part 1 — Quotex Demo Account  
*(Practice account with fake money)*

### What you will get
- An email  
- A password  
- A practice (demo) account  

### Steps

1. On your phone or computer, open Chrome / Safari.  
2. Go to the official Quotex website (search “Quotex official” or use the link your team gave you, often like **qxbroker.com**).  
3. Tap **Sign Up** or **Register**.  
4. Type your **email** (one you can open).  
5. Create a **password** and write it in your note.  
6. Choose a currency (any is fine for practice).  
7. Tick the agreement box → tap **Register**.  
8. Open your email inbox → tap the confirmation link if Quotex sends one.  
9. Log in to Quotex.  
10. Look at the **top right** of the screen (where money/balance is shown).  
11. Switch to **Demo** / **Practice** mode.  
12. You should see fake practice money (often about $10,000).  

### Write this in your note
```text
Quotex email: _______________
Quotex password: _______________
Mode: Demo (practice)
```

### Done when
You can open Quotex, see Demo balance, and the page looks like a normal trading screen.

---

# Part 2 — Telegram Alert Bot  
*(So the bot can send you messages)*

You need **two things**:
1. **Bot Token** = a long secret code  
2. **Chat ID** = your personal number in Telegram  

---

## 2A. Create the bot (get the Token)

1. Open the **Telegram** app.  
2. In Search, type: **BotFather**  
3. Open the account named **BotFather** (official).  
4. Tap **Start**.  
5. Type exactly: `/newbot` and send.  
6. BotFather asks for a **name**. Type any friendly name, example:  
   `RAFLAY Trading Alerts`  
7. BotFather asks for a **username**. It **must end with the word bot**. Example:  
   `RaflayTradeAlerts_bot`  
   (If it says “already taken”, try another name ending in `bot`.)  
8. BotFather sends a long code called a **token**. It looks like:  
   `123456789:AAHxxxxxxxxxxxxxxxx`  
9. **Long-press → Copy** that token.  
10. Paste it into your phone note.

### Write this in your note
```text
Telegram bot token: _______________
```

---

## 2B. Get your Chat ID (your Telegram number)

1. Still in Telegram, search: **userinfobot**  
2. Open **@userinfobot**.  
3. Tap **Start**.  
4. It will reply with your **Id** (a number like `987654321`).  
5. Copy that number into your note.

### Also do this
1. Search for **your new bot** (the username you created).  
2. Open it → tap **Start**.  
   (This allows it to message you.)

### Write this in your note
```text
Telegram chat ID: _______________
```

### Done when
You have both the long token and the chat ID number saved privately.

---

# Part 3 — Binance Practice Keys (Testnet / Playground)  
*(Fake crypto money for testing — NOT real Binance money)*

### You need first
A free **GitHub** account (like a free membership site used for login).

### If you do not have GitHub yet
1. Go to: https://github.com/signup  
2. Create an account with your email.  
3. Confirm your email if asked.  
4. Remember your GitHub password.

---

### Create Binance Testnet keys

1. Open this website: **https://testnet.binance.vision/**  
2. Click **Log In with GitHub**.  
3. Log in to GitHub.  
4. Click **Authorize** / allow access for Binance test network.  
5. You return to the testnet page.  
6. Click **Generate HMAC_SHA256 Key** (or similar “Generate Key” button).  
7. Give it a simple name, example: `trading-bot-test`.  
8. Click **Generate**.  
9. The website shows **two** codes:
   - **API Key**  
   - **Secret Key**  
10. Copy **both** into your phone note **right away**.  
    ⚠️ The Secret Key is often shown **only once**. If you close the page without copying, make a new key.

### Write this in your note
```text
Binance Testnet API Key: _______________
Binance Testnet Secret Key: _______________
```

### Important (simple words)
- This is **play money**.  
- It is **not** connected to your real bank or real Binance wallet.  
- Do **not** share the Secret Key with strangers.

### Done when
Both keys are saved in your private note.

---

# Part 4 — Exness Demo + MetaTrader 5  
*(Practice forex account)*

You need three things:
1. **Login number** (like an account number)  
2. **Password**  
3. **Server name** (a text name you must copy exactly)

---

## 4A. Create Exness demo account

1. Go to: **https://www.exness.com/**  
2. Tap **Sign Up** / Register.  
3. Complete registration (email, password, basic details as asked).  
4. Log in to your **Personal Area** (your Exness dashboard).  
5. Open **My Accounts**.  
6. Tap **Open Account** (or use Demo if one is already there).  
7. Choose:
   - **Demo** (not Real)  
   - Platform: **MT5**  
   - Type: **Standard** is fine  
8. Create / set a **trading password** → write it in your note.  
9. Tap **Create Account**.

---

## 4B. Copy Login and Server

1. Stay in **My Accounts**.  
2. Open the **Demo** tab.  
3. Tap your demo account to expand/open details.  
4. Find and copy:
   - **Login** (numbers)  
   - **Server** (text, copy exactly)  
   - **Password** (the trading password you set)

### Write this in your note
```text
Exness MT5 Login: _______________
Exness MT5 Password: _______________
Exness MT5 Server: _______________
```

---

## 4C. Install MetaTrader 5 and check it works

1. From Exness website, download **MetaTrader 5** (MT5) for your computer (Windows or Mac).  
2. Install it like any normal app.  
3. Open MetaTrader 5.  
4. Click **File** → **Login to Trade Account**.  
5. Paste:
   - Login  
   - Password  
   - Server  
6. Click **Login**.  
7. If it works, you will see your demo balance.

If the server list is empty:
- Click **File** → **Open an Account**  
- Search **Exness**  
- Pick the same server name from your note

### Done when
You can open MT5 and see your Exness demo account logged in.

---

# Part 5 — Sara’s approval of the accuracy rules  
*(Not a password — just a written “Yes”)*

1. Ask your developer/team for the file named **Accuracy Protocol** (or `ACCURACY_PROTOCOL`).  
2. Send that file to **Sara** (WhatsApp / email).  
3. Ask her to reply with a clear message like:

> I accept the Accuracy Protocol as the official test rule for the Quotex bot (more than 95% on demo testing).

4. Save her reply (screenshot or forward to yourself).  

### Done when
Sara has clearly said **Yes** in writing.

---

# Final checklist (tick on paper)

- [ ] Quotex demo email + password saved  
- [ ] Telegram bot token saved  
- [ ] Telegram chat ID saved  
- [ ] Binance Testnet API Key + Secret Key saved  
- [ ] Exness Login + Password + Server saved  
- [ ] Logged into MT5 successfully once  
- [ ] Sara’s written “I accept” saved  

---

# What to give your developer

Send them **only through a private channel** (or show your phone note in person):

1. Quotex email + password  
2. Telegram token + chat ID  
3. Binance Testnet API Key + Secret Key  
4. Exness Login + Password + Server  
5. Sara’s acceptance message / screenshot  

You do **not** need to understand coding.  
Your only job is: create accounts → save codes → hand them privately to the developer.
