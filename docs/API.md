# HTTP 接口

| 方法 | 路径 | 响应 |
| --- | --- | --- |
| GET | /health | 数据库就绪状态与 WAL 模式 |
| GET | /v1/actions | 可执行的业务动作名 |
| POST | /v1/actions/{action} | 执行 JSON 对象并返回 result 及 replayed |
| GET | /v1/audit?limit=25 | 最近已提交动作，limit 可取 1–100 |

POST 请求使用 application/json 和固定 Content-Length，最多 256 KiB。错误返回
`{"error":{"code":"…","message":"…"}}`。400 表示请求格式错误，404 表示路由或动作
不存在，409 表示状态冲突，422 表示业务参数非法，503 表示暂时不可用。

只有明确声明可重放的动作才使用 Idempotency-Key。业务读取始终重新读取状态或权限。
审计接口只返回动作、时间和输入摘要。

## 接待台换证与交班动作

| 动作 | 用途 |
| --- | --- |
| `register-reception-counter`、`register-visitor-group`、`register-reception-attendant` | 登记柜台、团体和馆员 |
| `issue-reception-credential` | 签发首版证件，条目录入 `register`、`accept`、`transfer` 三类安排 |
| `renew-reception-credential` | 换证并保存换证记录，按同一柜台实际增减的团体类别写 `changes` |
| `read-renewal-record` | 读取换证记录，可带 `day` 返回两张证件当天是否同时有效 |
| `inspect-reception-scope` | 查看某日生效证件的版本与可收范围 |
| `open-handoff-shift` | 建立交班：双方分层意愿、每份资料的柜台，并返回稳定排班 |
| `read-handoff-shift` | 查看已签收、剩余排班与仍在等待的资料 |
| `sign-handoff-document` | 按签收时资格与班表签收，可重放，同一份资料不会重复交出 |
| `read-handoff-receipt` | 按原单号回读当时的接件人和资料 |

换证记录只比较两张证件在各柜台的实际可收范围：`register` 与 `accept` 增加可收
团体，`transfer` 移走可收团体；只延长日期、范围不变时 `changes` 为空。交班意愿
按层给出，同一层为并列；只有双方互选且当天柜台资格成立才会配对。排班在无阻断对
（弱稳定）的前提下优先最多交件，再优先双方首选合计最多，结果确定可重放。已签收
的资料和馆员不再参与后续排班，重查时其余人员按此时资格与意愿重新匹配。

