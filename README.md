# GMB Auto Post: Veer Elevator Solution

Har alternate din Google Business Profile par apne aap ek post jaati hai, pehle se likhe content bank se aur website ki images se. **Poora free:** GitHub + Make.com free plan, koi AI key nahi.

**Flow:** GitHub (script agli post chunti hai, rules check karti hai, image taiyar karti hai) → Make.com webhook → Google Business Profile.

## Kaise chalta hai

| Rule | Kya hota hai |
|---|---|
| Kab | Roz 10 AM IST check hota hai; pichhli post ko 2 din hue hon to hi nayi post jaati hai |
| Order | Product → Blog → Product → Blog … (pehli post product ki, home page se) |
| Products | `config.yaml` ki list ke order mein; list khatam hone par phir upar se |
| Product keyword | Us page ke keywords mein se har baar agla; description mein hona **zaroori** |
| Product button | Baari-baari: **Learn more** (product page) / **Call now** (profile ka number) |
| Blogs | Website se, sabse naya pehle; saare ho jayein to phir naye se shuru |
| Blog description | Blog ka **title** + blog ke starting answer wala **keyword**: dono zaroori |
| Blog button | Hamesha **Learn more** → blog link |
| Post ka text | `bank_products.yaml` aur `bank_blogs.yaml` se (62 posts, pehle se likhi). Naya blog jo bank mein nahi hai: uska title + starting answer |
| Image | Usi page se. WebP apne aap JPG ban jaati hai. Jis product page par photo nahi, wo skip hota hai |
| Safety check | Post mein phone number, URL ya price ho, ya keyword/title na ho, to post nahi jaati |

Har post ka record `posts_log.csv` mein save hota hai.

## Ek baar ka setup

### 1. Make.com scenario
1. https://www.make.com par free account banao.
2. **Create a new scenario** → pehla module **Webhooks → Custom webhook** → **Add** → naam `veer-gmb-post` → **Save**. Jo URL mile use copy karo (ye **MAKE_WEBHOOK_URL** hai, ise secret rakho).
3. Make mein **Run once** dabao, phir PowerShell mein ye test data bhejo (URL apna daalo):
   ```powershell
   $b = @{type="product"; title="Bungalow Elevator & Lift"; summary="Test post"; action="LEARN_MORE"; action_url="https://veerelevatorsolution.com/"; image_url="https://veerelevatorsolution.com/wp-content/uploads/2026/12/where-to-place-a-lift-in-your-house-banner.png"; page_url="https://veerelevatorsolution.com/"; keyword="test"} | ConvertTo-Json
   Invoke-RestMethod -Method Post -Uri "YAHAN_WEBHOOK_URL" -ContentType "application/json" -Body $b
   ```
   Make "Successfully determined" dikhayega. Ab Make ko fields ke naam pata hain.
4. Webhook ke baad module jodo: **Google Business Profile → Create a Post**. GMB owner wale Google account se connect karo, apna account aur location chuno, aur fields map karo:
   - Summary → `summary`
   - Action type → `action` (map karke; values `LEARN_MORE` / `CALL` aati hain)
   - URL → `action_url`
   - Photo / media URL → `image_url` (agar ye field na dikhe to screenshot bhejo)
5. Uske baad module jodo: **Webhooks → Webhook response**: Status `200`, Body:
   ```
   {"ok": true, "post": "{{name}}"}
   ```
   (`name` Create a Post ke result se map karo.)
6. Create a Post par right-click → **Add error handler → Webhook response**: Status `500`, Body `{"ok": false}`. Isse fail hone par script ko pata chalega aur agle din wahi post dobara jayegi.
7. Scenario **Save** karo, scheduling **Immediately** rakho aur **ON** karo.

### 2. GitHub
1. GitHub par **public** repo banao (WebP se bani JPG images repo se hi GMB tak jaati hain).
2. Is folder ki saari files upload karo (`.venv` ke alawa).
3. **Settings → Secrets and variables → Actions → New repository secret**: naam `MAKE_WEBHOOK_URL`, value Make wala webhook URL.
4. **Actions** tab → *GMB auto post* → **Run workflow** → "Aaj hi post karo" tick → pehli asli post. GMB par check karo.

## Baad mein badlav
- Product jodna/hatana ya keyword badalna: `config.yaml` edit karo.
- Gap badalna: `days_between_posts`.
- Post fail ho to GitHub email bhejega; agle din wahi post dobara try hogi.
- Post ka text badalna: `bank_products.yaml` / `bank_blogs.yaml` edit karo, phir `python gmb_autopost.py check` chalao. Ye batata hai ki koi post rules todti hai ya nahi.
- Saari posts padhni hon: `content_bank_review.html` browser mein kholo.
- Bina post kiye agli post dekhni ho: `python gmb_autopost.py preview`.
- Bank khatam hone par (lagbhag 4 mahine) posts phir se ghoomengi. Naya batch likhwa kar bank files mein daal do.
- Webhook URL leak ho jaye to Make mein naya webhook bana kar GitHub secret badal do.
