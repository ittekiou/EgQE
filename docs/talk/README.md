# talk｜研究室の糸電話（tincan-phone）

ぽっと通話（potalk）を camp-us.net/talk/ に置いたもの。

- 元のソフト：ぽっと通話〈実験版〉 https://github.com/po-talk/po-talk.github.io （MIT License、作者 qramo / 倉本大資さん）
- 変えたところ（index.html）
  - TURN_WORKER_URL と CSP、preconnect → https://campus-turn.ittekiou.workers.dev/
  - appId → tincan-phone（本家とは別の部屋・ロビー）
  - Cloudflare Web Analytics のタグを削除
  - og:url / og:image を camp-us.net/talk/ に、favicon を相対パスに
- 入れていないもの：読み上げ用のモデル（vendor/onnxruntime・piper、models/）、ぽちっと通話（ptt/）、説明ページ類
- 中継用の Worker（campus-turn）のコードは別に保管（許可サイトは camp-us.net だけ）
