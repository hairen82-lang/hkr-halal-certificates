# TYS Beverage · Shopee 聊天自动回复

买家在 Shopee 聊天发问，程序每 10 秒检查一次，照问答表回答；不确定或敏感的转人工（聊天置顶、保持未读）。

## 怎样守住底线

| 底线 | 做法 |
| --- | --- |
| 只照问答表回答 | Claude 只选「哪一题」。买家用中文、答案也是中文时，答案一字不改发出；英文、马来文由 Claude 翻译，出现答案里没有的数字就拦下转人工 |
| 没填答案 | 一律转人工 |
| 不带离 Shopee | WhatsApp、电话、邮箱、站外链接、银行户口都会被拦下（只允许 `shopee.com.my` 链接） |
| 讲价、退款、退货、投诉、改地址、取消 | 中英马关键词直接转人工，不经过 AI；其他说法由 Claude 判断 |
| 订单状态 | 查 Shopee API，用固定句子回答；只回答买家本人的订单。过了发货期限、寄出超过 7 天、多包裹等情况转人工 |
| 上线要确认 | 默认只记录不发送；`live` 模式要先运行 `approve-live` 并输入「确认上线」 |

同事亲自回复后，机器人在那个聊天安静 12 小时；转人工后安静 24 小时。

转人工时会先发问答表「看不懂、表里没有的问题」那句话，同一个聊天 24 小时内只发一次。文字在表里改；不想发就把 `SEND_HANDOFF_NOTICE` 改成 `false`。

## 更新问答表

1. 在 Claude Sheet 填「你的答案」，下载 CSV。
2. 覆盖服务器上的 `faq.csv`。程序会自动读新的，不用重启。
3. 运行 `python -m bot check`，看哪些题还没生效。

下载的 CSV 也包含 WhatsApp 的题目（例如银行户口），程序会跳过，但**不要把它上传到公开的 GitHub**。

## 安装（Ubuntu 服务器）

```bash
sudo useradd --system shopeebot
sudo cp -r shopee-bot /opt/shopee-bot && cd /opt/shopee-bot
sudo python3 -m venv .venv && sudo .venv/bin/pip install -r requirements.txt
sudo cp .env.example .env && sudo nano .env
sudo mkdir -p data && sudo chown shopeebot data .env && sudo chmod 600 .env
```

下面的指令都在 `/opt/shopee-bot` 里，用 `sudo -u shopeebot .venv/bin/python -m bot …` 运行：

| 指令 | 用途 |
| --- | --- |
| `check` | 检查问答表 |
| `ask "有 halal 吗"` | 试问一句，不连 Shopee |
| `evaluate` | 跑 `tests/cases.csv` 的 124 句测试问句（会用到 Claude API 额度） |
| `auth-url`，然后 `auth <code>` | 授权店铺；code 在授权后跳转的网址里，10 分钟内有效 |
| `probe` | 只读检查聊天、订单接口有没有权限 |
| `run` | 启动 |
| `report` | 导出记录（Excel 可开） |
| `gaps` | 列出顾客问了、但问答表答不到的问题，照这个补答案 |
| `approve-live` | 确认正式上线 |

24 小时运行：

```bash
sudo cp shopee-bot.service /etc/systemd/system/ && sudo systemctl enable --now shopee-bot
```

马上停掉：

```bash
sudo systemctl stop shopee-bot
```

## 上线步骤

1. `check`、`evaluate` 通过。
2. `BOT_MODE=dry_run` 跑几天，用 `report` 看它「打算怎样回」。
3. `BOT_MODE=test`，`TEST_BUYER_IDS` 填自己的买家账号，实际对话试一轮。买家 ID 不在 `report` 里，可在 `data/bot.sqlite3` 的 `log.buyer_id` 查到。
4. 老板确认后运行 `approve-live`，把 `BOT_MODE` 改成 `live`，重启。

## 接上真实店铺后要核对的事

Shopee 官方文件在开发时打不开，聊天接口是照第三方开源 SDK 的定义写的，还没在真实店铺验证：

- 未读聊天的翻页方向和时间单位（`probe`、`dry_run` 会看到）。
- 聊天里的 `to_id` 是否等于订单里的 `buyer_user_id`。如果不等，订单问题会全部转人工，不会答错人。
- Shopee 自带的自动回复会被当成「同事已回复」，机器人就会安静。上线前请在 Seller Centre 关掉自带的自动回复。

聊天记录存在 `data/`，90 天后自动删除。

开发测试：`pip install pytest && python -m pytest`
