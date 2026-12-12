ETH Quant v8 - 24/7 Free Cloud Telegram Alerts (GitHub Actions)
===============================================================

1. GitHub (https://github.com) par login karein aur '+' -> 'New repository' banayein:
   - Repository name: eth-quant-v8-alerts
   - Visibility: Private chunein (~1,440 min/month, 2,000 free mins ke andar) -> Create repository.

2. Is ZIP ko extract karein aur saari files (including '.github' folder) repo mein upload karein:
   - Repo page par 'uploading an existing file' par click karein.
   - 'delta_eth_quant_v8_bot.py', 'requirements.txt', 'eth_quant_v8_state.json', aur '.github' folder drag-and-drop karke 'Commit changes' dabayein.

3. Telegram Secrets add karein (100% encrypted):
   - Repo mein: Settings -> Secrets and variables -> Actions -> 'New repository secret'
   - Secret 1: Name = TELEGRAM_BOT_TOKEN  | Value = apna BotFather token
   - Secret 2: Name = TELEGRAM_CHAT_ID    | Value = 5243942491

4. Test karein (1-Click):
   - Upar 'Actions' tab -> 'ETH Quant v8 - 30m Telegram Alerts' -> 'Run workflow'
   - 'Send a test Telegram message?' par tick karein -> 'Run workflow' dabayein.
   - 30 second mein aapke @Abhi_eth_bot par Telegram test alert aa jayega!
   - Iske baad har 30 minute (:02 aur :32 par) yeh 24/7 khud chalega — laptop band ho tab bhi!
