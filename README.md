# astrbot_plugin_ylgwlo_redeem

[ylgwlo](https://github.com/Lawaxi/ylgwlo/)（QQ 群抽老婆）的**兑换功能**独立插件：

- 私聊机器人发送 `兑换`（可配置），获取带 token 的兑换链接
- WebUI（单页、无登录）：显示 UID、金币、抽奖次数；20 金币兑换 1 次抽奖次数；把卡牌批量兑换为金币（每张 情愫/10 金币）
- 与 ylgwlo 插件**共用同一个数据库**，只读写兑换需要的 `users` / `lottery_records`

## 使用前

1. 本插件的 `db_*` 配置要与 ylgwlo 插件填**同一个数据库**。
2. **ylgwlo 插件需是支持 `users.entries`（冷却中自动使用抽奖次数）和 `lottery_records.redeemed`（已兑换不显示）的版本**，
   否则兑换来的抽奖次数不会被消耗、已兑换的卡牌仍会出现在「我的老婆」里。
3. 如果 ylgwlo 插件里自带了兑换功能，请在它的配置里把 `web_enable` 关掉，否则两个插件会抢同一个端口（5052）、同时响应「兑换」。
4. 启动时本插件会幂等地补齐字段：`users.entries`、`users.coins` 改为 `DECIMAL(12,1)`、`lottery_records.redeemed`。
   表本身由 ylgwlo 插件创建，表不存在时只打警告，先启动 ylgwlo 再重载本插件即可。

## 配置

| 配置项 | 说明 |
| --- | --- |
| `db_host` `db_port` `db_user` `db_password` `db_name` | 数据库，与 ylgwlo 相同 |
| `bring_threshold` | 带走的最低情愫，≥ 该值卡牌为橙色外框（与 ylgwlo 保持一致） |
| `redeem` | 私聊指令，默认 `兑换` |
| `web_enable` `web_host` `web_port` | WebUI 开关、监听地址（默认 `0.0.0.0`）、端口（默认 `5052`） |
| `web_root` | 发给用户的链接开头，如 `http://1.2.3.4:5052`；留空为 `http://localhost:端口` |
| `entry_cost` | 兑换 1 次抽奖次数所需金币，默认 20 |
| 各类 `*Msg` | 提示文案 |

## 说明

- 按 QQ 号检查该用户在系统中有几个账号（每个账号对应一个群）：没有回「无账号」；一个直接发链接；多个则列出选项，回复序号继续。
- token 仅保存在内存中，机器人不重启则一直有效，同一账号重复获取得到同一个链接。
- **群临时会话**：OneBot 11 没有发送/回复群临时会话的 API，对方不是好友时机器人无法私聊回复（retcode 1500）。
  收到来自群临时会话（事件 `sub_type == "group"`）的「兑换」时，会在群里 @ 对方提示先添加好友，不再尝试私聊。
- 成员照片由服务器代理拉取并缓存（源站需要 Referer），拉不到时显示默认头像。

## License

AGPL-3.0，见 LICENSE。
