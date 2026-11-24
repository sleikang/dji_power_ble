# DJI Power BLE 协议解包笔记

对象：`dji-home_2928_1.7.5_22640_official_sec_sign.apk`（大疆 DJI Home 1.7.5，250 MB）。
工具链：直接解包 APK 的 zip 结构 + 对 Flutter AOT 快照 `lib/arm64-v8a/libapp.so` 与
`libdatajar.so` 做字符串/常量提取，再用真实设备抓包结果做交叉校验。

关键结论：**这款 APK 是 Flutter 应用，`classes.dex` 只有 20 KB**，Java 层只是壳，
真正的大疆电源蓝牙协议在 Dart AOT 代码（`libapp.so`，38 MB）里，
所以传统 jadx 反编译拿不到协议细节，走的是"原生库字符串 + 帧结构"路线。

## 1. APK 结构事实

| 文件 | 大小 | 说明 |
| --- | --- | --- |
| `classes*.dex` | 合计 0.02 MB | Flutter 壳，只有插件注册 |
| `lib/arm64-v8a/libapp.so` | 38 MB | Dart AOT 快照，业务逻辑在此 |
| `lib/arm64-v8a/libdatajar.so` | 19 MB | 大疆原生 `DataJar` 数据/链路库 |
| `assets/flutter_assets/packages/power_dji/` | — | 电源业务的 Flutter 资源 |
| `assets/flutter_assets/assets/debug_info.json` | 923 B | 调试信息 |

## 2. 从 APK 里直接提取到的 GATT 信息

在 `libapp.so` 的字符串池里能直接命中以下 UUID（`0000xxxx-0000-1000-8000-00805f9b34fb`）：

```
0000a002   服务：主链路（a002 / c304 / c305）
0000c304   写特征（Write / Write-Without-Response）
0000c305   通知特征（Notify）
0000fff0   服务：兼容链路（fff0 / fff5 / fff4）
0000fff5   写特征
0000fff4   通知特征
00002902   通知描述符 CCCD
```

应用按"先 a002、后 fff0"的顺序探测，两套布局等价，本插件在连接时自动选择设备实际暴露的那一套。

## 3. 报文层：V1 / DUML 帧

`libapp.so` 中存在这些日志字符串，直接说明帧类型与字段：

```
decoded V1 message cmdSet=
V1 encryption session is unavailable for cmdSet=0x
buildMessage failed, drop malformed V1 frame
sendData failed for V1 fragment length=
_checkAuthResult: negotiated V1 security session failed
prepareSecureSessionForPairing / secConnCryptEcdh / ECDH request failed
doOfflineBind,startBind error code:
, pairKey:
```

帧结构（`.so` 里的 "V1 message" 即大疆 DUML 帧，字节序小端）：

```
0     0x55                       魔数
1     长度低 8 位
2     长度高 2 位 | 版本<<2      版本固定 1
3     CRC-8（反射 0x8C，初值 0x77，覆盖 0..2）
4     源地址                      手机 App = 0x02
5     目的地址                    电源 = 0xAB
6..7  序号 u16                   请求/应答配对
8     属性字节 pack<<7 | ack<<5 | 加密(低 3 位)
9     命令集                      大疆电源 = 0x5A
10    命令号
11..  载荷
末尾  CRC-16（反射 0x8408，初值 0x3692，覆盖整帧去掉自身）
```

属性字节（byte 8）的加密位：

| 值 | 含义 |
| --- | --- |
| 0x20 | ack-before，明文（Power 1000 V2 / 2000 / Mini 等） |
| 0x26 | ack-before + AES-256 载荷（初代 Power 1000） |
| 0x80 / 0x86 | 设备应答 |
| 0x06 | 初代机的加密主动推送 |

初代 Power 1000 用固定密钥 AES-256-CBC + PKCS7 包住"载荷"，帧头仍明文。
该固定密钥与 IV **不在本 APK 的字符串里**（已核对 `libapp.so` 命中数为 0），
是社区对初代机抓包后确认的；插件把它作为"老机型专用兼容层"单独隔离，
其它机型全程走纯明文 V1 帧。

## 4. 命令集 0x5A

| 命令 | 方向 | 用途 |
| --- | --- | --- |
| 0x6A | App→电源 | 本地认证：`00` 取 4 字节 challenge，`01` 回 challenge + 32 字符 pair key |
| 0x60 | App→电源 | 按 key 读配置（GET） |
| 0x61 | 电源→App | 电量/功率/接口遥测主动推送 |
| 0x62 | 电源→App | 配置快照推送（属性含 ack 位时需回 `01` 应答） |
| 0x63 | App→电源 | 按 key 写配置（SET），逐 key 返回状态 |
| 0x66 | 电源→App | HMS 健康告警原始报文 |

GET 载荷 = `0x00` + 每个 key 追加 `(key, 0x10)` 两字节；应答 = 状态 u32 + 16 字节
键值头（`00 00 10 00` + u64 时间戳 + 4 字节填充）+ `key(1) 0x10 len(u16) value` 记录。
SET 载荷 = 同一套键值头 + 记录，并**必须**追加客户端规则记录 `0x0E`
（长度 u16 + ASCII 文本 `1e00efffff3f`），否则设备侧不改任何东西。

## 5. 配置 key

| key | 内容 | 本插件实体 |
| --- | --- | --- |
| 0x00 | 固件、无线模块固件、额定容量、循环次数、维护充电 | 传感器（诊断） |
| 0x01 | 加电包列表（u16 序号、电量 0.01 %、容量、循环、温度 0.01 ℃、SN、固件） | 每包 5 个传感器 |
| 0x02 | 网络/云端连接状态 | "云端已连接" |
| 0x04 | 配件（类型 + 固件） | 太阳能/行车输入汇总 |
| 0x05 | 充电/放电上限（u32 最大/最小/当前 ×2） | 2 个 number |
| 0x06 | 备电保留：可用、开关(1 开/2 关)、电量 u16 | 开关 + number |
| 0x0A | 车载充电器（开关、模式、5 组 12 字节设置） | 开关/选择/5 个 number |
| 0x0C | 整机休眠、屏幕息屏、交流断电超时（u32 秒）+ 温标 | 2 个 number + 选择 |
| 0x0D | 端口开关行（type, seq, 1 开/2 关, 尾部保留） | 交流开关 + 各端口开关 |
| 0x0E | 设备规则位图（u16 长度 + ASCII hex → u16 数量 + 位图） | 能力开关的门控 |
| 0x15 | 时区偏移 u16 | 诊断传感器 |
| 0x16 | 峰谷电价时段（每条 10 字节） | 服务 `set_time_periods` |
| 0x18 | 节能（Energy Saver）86~103 字节记录 | 模式选择 + 3 个功率 number + 3 个开关 |
| 0x1B | 照明灯：状态(1 关/2 开/3 SOS)、亮度、下限、上限 | 开关 + 亮度 number |

## 6. 遥测 0x61

TLV 树：`0x3030` 总功率（输出 u16、输入 u16）→ `0x3031` → `0x3032` 分组（组类型 u8）
→ `0x3033` → `0x3034` 端口行（序号、接口类型、开关、输出 u16 W、输入 u16 W）
→ `0x3035/0x3036` 用电设备行；`0x3038/0x3039/0x303A` 配件输入（形式、功率、电压）。
电池：`0x3020` 电量（0.01 %）、剩余分钟 u16、时间类型（0 放电/1 充电/2 充电完成）、
主电池电量、温度（0.01 ℃，偏移 9）、充放电状态。

## 7. APK 里存在、但本插件**没有**实现的部分

- `prepareSecureSessionForPairing` / `secConnCryptEcdh` / `ECDH request failed`：
  应用还支持在 V1 之上再套一层 ECDH 协商的"安全会话"。社区实测的
  Power 1000 V2 / 2000 / Mini 走的是 0x6A + pair key 的明文认证路径；
  如果某台设备坚持 ECDH 会话，本插件会在认证阶段失败（日志会给出 status）。
- `LDM` 相关的 `LdmPowerOff` / `LdmReboot` / `armForLdmReboot`：属于 DJI 其它品类
  设备的 LDM 通道，电源侧没有对应的 0x5A 命令，因此插件不提供关机/重启按钮。
- 云端 `power/home-api` 接口（`AppReqPowerSourceUpdate` 等类名）：协议走的是
  HTTPS 账号接口，不属于 BLE 范畴。

## 8. 云端账号接口（只为一次性取 pair key）

`libapp.so` 里能直接命中的云端字符串：

```
account.dji.com           账号中心域名
cr-app                    AppId-Mc 的值
43421d0a-c0bf-4467-9542-3159cc6000cb   Sign-Mc 的 HMAC 密钥
ClientName-Mc / DeviceId-Mc / AppId-Mc / InvokeId-Mc / Timestamp-Mc / Sign-Mc
user_login / validate_captcha / vcode?srandom= / srandom / captchaTicket
x-member-token
users/devices/list
home-api*.djigate.com
```

签名算法（`Sign-Mc`）：把
`AppId-Mc{cr-app}` + `ClientName-Mc{客户端}` + `DeviceId-Mc{设备}` +
`InvokeId-Mc{DeviceId-Mc时间戳+随机}` + `Timestamp-Mc{秒级时间}`
按顺序拼成字符串，用上面那把密钥做 HMAC-SHA1，再 base64 —— 与 APK 里的拼接口径一致。

登录顺序：`vcode` 取图 → `validate_captcha` 换 `captchaTicket` → `user_login`
（必要时带 `emailCode`/`verificationCode` 过两步验证）→ 拿到 member token →
`GET /app/api/v1/users/devices/list`（请求头 `x-member-token`）→ 从
`dy_devices` / `cr_devices` 的 `pair_info.pair_key` 取本地密钥。

实测结果（2026-11，CN 区账号，DJI Home 1.7.5 签名头）：

| 请求 | 返回 | 含义 |
| --- | --- | --- |
| `user_login` 不带 ticket | `605` `ticket empty !` | 必须带图片验证码 |
| `validate_captcha` 字符错 | `524` `vCode error.` | 换一张图重试 |
| `user_login` 复用旧 ticket | `604` `ticket invalid !` | ticket 一次性的 |
| 正常流程 | `0` `ok`，`data.token` 形如 `CN_...` | 拿到 member token |
| `GET home-api-hz.../users/devices/list` | `0`，`data.dy_devices[].pair_info.pair_key` | 直接拿到 32 位 key |

三处需要说明：

- `ClientName-Mc` 的取值（`android-<版本>`）在字符串池里没有完整常量，是拼出来的，
  实测用 `android-1.7.5`（与 APK 版本一致）可以正常登录，其它版本值未验证。
- 图片验证码是 100×30 的标准 PNG（4 个字母数字），不是 App 里那套阿里滑块
  （`aliCaptchaV2` / `captchaVerifyParam` 属于 App 端风控 SDK，`apprest` 这条 Api 链路不走它），
  所以纯文本表单足够，不需要在 HA 里模拟拖拽。
- `home-api` 有 vg / 无前缀 / hz 三个域，token 与区域相关；CN 区账号（token 前缀 `CN_`）
  的设备列表在 **hz** 上，代码按 hz → 主域 → vg 顺序尝试，命中即返回。
- 设备行里除 `base_info.name/sn` 外还有 `online_status`、`battery`、`is_charging` 等云端状态，
  本集成不用它们（本地 BLE 已经是实时数据），只取 `pair_info.pair_key` / `pair_uuid`。
