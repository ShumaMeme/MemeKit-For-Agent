---
name: Skill
description: 使用 MemeKit For Agent 为 Android 手机获取 Root 权限（含 USB 驱动检测、Bootloader 解锁、boot/init_boot 分区判定、OTA 解包、Magisk/KernelSU/SukiSU/APatch 修补与刷入）。当用户说"帮我 root 手机""解锁 BL 后刷 root""手机连不上电脑""fastboot 认不到设备""校验刷机包对不对"时使用。
version: "5.2.0"
---

# MemeKit Root 技能

> 配套 **MemeKit For Agent V5.2.0**（命令行版）。图形界面版 MemeKit 的操作逻辑完全一致，
> 只是入口从"点按钮"换成"敲命令"。

你操作的是**真机：会变砖、会清空数据、不可撤销**。
这份技能的重点不是"怎么刷"，而是**每一步该不该继续、什么时候必须停下来让人动手**。

## 目录

- [一、找到命令](#一找到命令)
- [二、铁律](#二铁律)
- [三、完整流程](#三完整流程)
- [四、分步流程（想更稳时用）](#四分步流程想更稳时用)
- [五、决策表](#五决策表)
- [六、错误码处置](#六错误码处置)
- [七、表达要求](#七表达要求)

---

> **分工**：软件只做输入与输出——执行命令、把事实写成 JSON / 结构化 stderr 事件。
> 它不会生成"请点哪里、请看屏幕"这类面向人的提示，也不会替你决定该不该问用户。
> **判断、决策、与用户沟通全部在你这边，依据就是本 SKILL。**
> 软件里出现的 `user_action_required` 是事件名，不是给用户的文案；
> `hint` 里是 `cause=...` 这类原因枚举，不是操作教程。

## 一、找到命令

| 平台 | 命令 |
|---|---|
| Windows | `memekit-agent`（安装包已加 PATH）；找不到就用 `C:\Program Files\MemeKit For Agent\MemeKit-Agent.exe` |
| macOS | `/Applications/MemeKit For Agent.app/Contents/MacOS/memekit-agent` |

选定后把**路径记下来**，后续命令复用，不要每步重新判断。

> 这个程序有一个**命令行控制台窗口**（双击图标或用 `gui` 子命令打开），那是给人看输出用的。
> 你是 Agent，只执行命令、读 stdout/stderr，不要去"打开窗口"，也不要让用户去点。

---

## 二、铁律

1. **不查环境不动手。** 任何操作前先 `doctor`：
   adb / fastboot / 修补逻辑 / 管理器 APK / USB 驱动 / PATH / 中文路径，一次查完。
2. **不查驱动不怀疑线。** Windows 上"设备看不见"，先 `driver status`，
   **不要**一上来就让用户换线、重装手机驱动、重启电脑。
3. **不看锁状态不 Root。** `bl status` 返回 `unlocked=false` 时刷入一定失败，先解锁。
4. **解锁前必须说清代价。** 清空全部数据 + 失去保修 + 部分银行/支付类 App 不可用。
   得到明确同意才执行。
5. **分区不能猜。** 用 `info` 的 `recommended_partition`，不要按 Android 版本自己推。
   Android 13+ 的 GKI 机型 ramdisk 在 `init_boot`——**刷 boot 等于白刷**。
   A/B 机型的真实分区名带槽位（`init_boot_a`），CLI 已自动处理，你不需要自己拼。
6. **镜像必须与固件同版本，且必须机器校验。**
   一律以 `payload verify` 的结果为准，不接受"应该是对的"这种口头保证。
6.1 **绝不"降级试别的版本"。** 搜不到完全一致的包，就停下来让用户去找。
   版本差一点在别的场景也许能开机，但引导镜像不行——内核和 ramdisk 对不上就是卡 logo。
   **搜不到是搜索结果的问题，拿错包是变砖。**
6.2 **装 APK 前必须先提醒用户看手机。** 国内厂商系统普遍拦 adb 安装，弹窗不点就是失败，
   而且失败信息看起来像"包坏了"。提前一句话，省一轮排查。
7. **不可逆动作前先 dry-run。** 把 `--dry-run` 的结果翻译成人话给用户，确认后再 `--yes`。
8. **能分步就别一把梭。** `root patch` 只修补、不碰分区，可以放心重试；
   `root flash` 才是不可逆的那一步。用户犹豫时优先分步。
9. **绝不承诺 100% 成功。** 提前说清最坏情况是可救的（官方固件回刷），但风险由用户承担。

---

## 三、完整流程

```
① memekit-agent doctor
   ├─ usb_driver 不通过 → driver status → DRIVER_MISSING 就 driver install
   │    ⚠ 装完提醒：重新插拔数据线，安装向导要用户自己在电脑上点完
   ├─ bin_dir / root_managers 不通过 → 告知缺文件，不要自己下载
   ├─ patch_logic 不通过 → 修补逻辑缺失（安装包损坏），让用户重装一次
   ├─ on_path 不通过 → 改用绝对路径调用（不影响流程）
   └─ 全通过 → 继续

② memekit-agent devices
   ├─ 无设备 → 回到 ① 查驱动
   ├─ unauthorized → 让用户看手机屏幕点「允许 USB 调试」
   ├─ 多台 → 问用户要序列号，之后所有命令都带 --serial
   └─ 一台 system 模式 → 记下 serial

③ memekit-agent info --serial X
   拿到：rom / abi / has_boot / has_init_boot / recommended_partition /
        bootloader_unlocked / oem_unlock_allowed

④ memekit-agent bl status --serial X        ← 即使 ③ 给了锁状态，也再确认一次
   ├─ unlocked=true → 跳到 ⑥
   ├─ unlocked=false + oem_unlock_supported=false → 停。官方不支持
   ├─ unlocked=false + oem_unlock_allowed=false
   │     → 停。让用户去「开发者选项 → OEM 解锁」打开（小米需登录账号并等 7 天）
   ├─ unlocked=false + oem_unlock_allowed=null
   │     → 系统没暴露这个属性（一加/OPPO 的 ColorOS 常见）。
   │       不要说"开关没打开"，让用户自己在开发者选项里确认；
   │       一加/OPPO 还要先用官方「深度测试」申请解锁资格
   └─ unlocked=false + 前置条件齐全 → ⑤

⑤ 解锁（会清空数据，必须用户明确同意）
   a. 告知代价，拿到"可以/确认/解锁吧"
   b. memekit-agent reboot --to bootloader --serial X --yes
   c. 等 10 秒，devices 确认已在 bootloader
   d. memekit-agent bl unlock --serial X --yes
      ⚠ CLI 只输出结构化事件：
        {"stage":"user_action_required","action":"confirm_unlock_on_device",
         "timeout_sec":90,"blocking":true}
        设备端这时会出现英文确认界面，命令阻塞等待。
        **由你组织语言**立刻、明确地告诉用户：
        「现在看手机屏幕，用【音量键】选到 Unlock The Bootloader，再按【电源键】确认，90 秒内有效。」
   e. 成功 → 手机自动格式化并重启，首次开机很久（5~15 分钟），提前告知
   f. 失败分两种，处置完全不同：
      · OEM_UNLOCK_DISABLED  → 厂商拒绝。不要重试！查 OEM 开关/账号绑定/等待期
      · UNLOCK_NOT_CONFIRMED → 用户没按键。问是否重试，可加大 --timeout
   g. 失败且用户同意：memekit-agent bl recover --serial X --yes

⑥ 获取全量包（你负责搞定，别一开始就甩给用户）
   目标：拿到与 ③ 里 ro.build.display.id / ro.build.id **一致**的全量包。
   检索要素：机型代号（③ 没有就 adb 读 ro.product.device）+ 版本号 + "OTA"/"payload"。

   验收标准（任一不满足就换包，不要凑合）：
   ├─ payload list 能列出分区，且含 boot 或 init_boot
   │    └─ NOT_OTA_PACKAGE → 是小米那类 .tgz 线刷包，解开取 images/ 里的 img，走 --boot
   └─ payload verify 返回 match=true
        └─ match=false → **停**，把差异说清楚（包里哪版、设备哪版），换包重来，不要 --force

   搜不到就换检索方式，**多轮**搜，不要搜一次就放弃：
   · 换引擎：Google、Bing、百度都试（中文机型百度命中率高）
   · 换关键词：机型代号 / 市场名；"OTA"/"payload"/"固件"/"刷机包"/"ROM"
   · 换写法：中英文各试；加 "payload_dumper"/"full OTA" 这类限定词
   · 换站点：官方社区、XDA、机型论坛、GitHub 固件归档仓库

   仍然查不到，才请用户提供，并说清三件事：
   ① 要哪个版本（把 ro.build.display.id 原样给他）
   ② 要什么文件（OTA zip / payload.bin / images 里的 boot 或 init_boot.img）
   ③ 为什么必须这个版本（差一个 OTA 会卡开机）

   ⛔ 无论搜不到还是校验不过，**都绝不使用版本不同的包**。

⑦ 预演（秒出，不解包）
   memekit-agent root install --rom <包> --manager magisk --serial X --dry-run
   回报 partition / image_kind / will_extract / warnings，翻译成人话请求最终确认。

⑧ 执行
   memekit-agent root install --rom <包> --manager <mgr> --serial X --yes
   先解包（几分钟，进度在 stderr），再装管理器 APK，然后修补、刷入、重启。
   过程会重启两次，提前告知屏幕会黑、会重启。

   ★ 装 APK 那一步会往手机上推安装弹窗，国内厂商（小米/红米、vivo/iQOO、
     OPPO/一加、荣耀）基本都拦，这是常态不是异常。
     CLI 只输出结构化事件：
       {"stage":"user_action_required","action":"confirm_apk_install",
        "manager":"Magisk","blocking":true}
     读到后**由你组织语言**提前问用户，不要等失败再说。

⑨ root install / root flash 返回 rooted=true 即视为 Root 成功
   ★ 不要用 `su -c id` 之类命令再复核：KernelSU / SukiSU / APatch 这类
     内核级管理器默认不给 Shell 授权时，su 永远失败，会把已经成功的 Root 误报成失败。
     是否放行 Shell 是管理器里的一项设置，不是本工具的判定项。
```

---

## 四、分步流程（想更稳时用）

一把梭适合"包已经确认、用户已经同意、设备已经解锁"。除此之外，建议拆成三步：

```
A. 解出镜像（不动手机）
   memekit-agent payload list   --rom <包>
   memekit-agent payload verify --rom <包> --serial X
   memekit-agent payload extract --rom <包> --partitions init_boot --out ./out

B. 只修补（不碰分区，可反复重试）
   memekit-agent root patch --boot ./out/init_boot.img --manager magisk --dry-run
   memekit-agent root patch --boot ./out/init_boot.img --manager magisk --yes
   → 产物在 work/patch/patched_init_boot_*.img，返回体里有绝对路径

C. 再刷入（不可逆，最后一次确认）
   memekit-agent root flash --image <patched> --partition init_boot --serial X --dry-run
   memekit-agent root flash --image <patched> --partition init_boot --serial X --yes
```

什么时候必须走分步：

- 用户只想先看看"修补能不能成功"，不想马上改系统
- 上一次刷入失败、镜像已经补好，不想再等几分钟重补
- 需要在刷之前把产物路径报给用户，让"人确认"发生在不可逆动作之前

`root patch` 支持 `--skip-apk-install`：只补镜像、不在手机上装管理器 App。

---

## 五、决策表

**驱动诊断（`driver status` 的 diagnosis）**

| diagnosis | 含义 | 动作 |
|---|---|---|
| `NO_DEVICE` | 系统里没有任何 Android USB 设备 | 这才是查线、查口的时候 |
| `DRIVER_MISSING` | 插着手机但系统没认出来 | `driver install --which fastboot`，装完重新插拔 |
| `DEVICE_VISIBLE` | 系统认出来了 | 问题不在驱动，去查 adb 授权或设备模式 |

**锁状态**

| 组合 | 结论 |
|---|---|
| `unlocked=true` | 可直接 Root |
| `unlocked=false` + `oem_unlock_supported=true` + `oem_unlock_allowed=true` | 可尝试解锁 |
| `unlocked=false` + `oem_unlock_allowed=false` | 先让用户打开 OEM 解锁开关 |
| `unlocked=false` + `oem_unlock_allowed=null` | 属性未暴露（一加/OPPO 常见）：让用户自己确认，别断言"没打开" |
| `unlocked=false` + `oem_unlock_supported=false` | 官方不支持，停止 |

**分区（最容易错的一步）**

| 设备 | 镜像 | 分区 |
|---|---|---|
| 有 init_boot | init_boot.img | `init_boot` |
| 有 init_boot | boot.img | **错误**，CLI 报 `WRONG_PARTITION`，换镜像 |
| 只有 boot | boot.img | `boot` |
| 只有 boot | init_boot.img | **错误**，CLI 报 `WRONG_PARTITION` |

> `info` 里如果出现 `partitions_unknown`，说明读不到分区表（Android 14+ 收紧 SELinux 后常见）。
> 这时以 `payload list` 里包内分区为准，CLI 的 `--rom` 路径已经这样处理。

**管理器**

| 场景 | 推荐 |
|---|---|
| 无偏好 | `magisk`（兼容性最好、资料最多） |
| 要隐藏性 / 内核级 | `kernelsu` 或 `sukisu` |
| 不想改 boot / 要 APatch | `apatch` |
| GKI 内核、想改动最小 | `kernelsu` |

---

## 六、错误码处置

| code | 含义 | 动作 |
|---|---|---|
| `TOOL_MISSING` | 缺 adb/fastboot 或 bin 目录 | 重装一次；检查安装目录 `bin/`（macOS 在 `bin/darwin/`） |
| `MANAGER_APK_MISSING` | 缺管理器 APK | 安装包自带全部 APK；缺失说明目录被改动过，重装 |
| `DRIVER_MISSING` | Windows 驱动没装 | `driver install`，装完重新插拔 |
| `DEVICE_NOT_FOUND` | 没设备 | 先 `driver status`，再查线 |
| `MULTIPLE_DEVICES` | 多台设备 | 问用户要序列号，别猜 |
| `WRONG_MODE` | 模式不对 | 按 hint 用 `reboot` 切模式，等 10 秒再查 |
| `OEM_UNLOCK_DISABLED` | 厂商拒绝解锁 | 停。查 OEM 开关/账号/等待期，别重试 |
| `UNLOCK_NOT_CONFIRMED` | 命令发了但没按键 | 问是否重试，加 `--timeout 180` |
| `UNLOCK_FAILED` | 全部命令失败 | 可能要官方解锁工具，停并说明 |
| `WRONG_PARTITION` | 镜像与分区不匹配 | 换正确镜像，别加 `--force` |
| `IMAGE_MISMATCH` | 镜像大小/格式不对 | 换官方原包里的镜像 |
| `BOOTLOADER_LOCKED` | 未解锁就刷 | 回流程 ④ 先解锁 |
| `VERIFIED_BOOT_ON` | AVB 校验开着 | 停，说明需先关 dm-verity/AVB |
| `ROM_VERSION_MISMATCH` | 包与设备版本/机型不符 | 停。念出差异让用户换包，别加 `--force` |
| `NOT_OTA_PACKAGE` | 包里没有 payload.bin | 线刷包或增量包，让用户给 images/ 里的 img |
| `PAYLOAD_DEFLATED` | 包内 payload 被压缩存储 | 让用户先只解出 payload.bin |
| `PAYLOAD_DEPS_MISSING` | 解包依赖缺失 | 正常不该出现；让用户重装一次 |
| `PARTITION_NOT_IN_ROM` | 包里没有目标分区 | 包的机型不对，或设备该用另一个分区 |
| `APK_INSTALL_BLOCKED` | 手机拒绝安装（弹窗没人点，或「USB 安装」关着） | 让用户去开发者选项打开「USB 安装」/ 关纯净模式，重试一次 |
| `APK_INSTALL_CANCELED` | 用户点了取消或弹窗超时 | 直接重试，提醒这次盯着屏幕 |
| `APK_INSTALL_VERIFY_BLOCKED` | 安装校验拦下 | 关「纯净模式」「安装校验」再试 |
| `APK_INSTALL_SIGNATURE_CONFLICT` | 同包名不同签名 | 让用户先在手机上卸载旧管理器 |
| `APK_INSTALL_DOWNGRADE` | 手机上版本更新 | 换新版 APK，或先卸载 |
| `APK_INSTALL_NO_SPACE` | 存储不足 | 清理空间 |
| `APK_INVALID` | APK 损坏/架构不符 | 换一份官方 APK |
| `USB_UNAUTHORIZED` | USB 调试没授权 | 拔插线，让用户在手机上点「允许」 |
| `PATCH_FAILED` | 修补失败（**没碰任何分区**） | 可直接重试；仍失败换管理器或确认 APK 完整 |
| `PATCH_OUTPUT_MISSING` | 修补跑完但没产物 | 重试一次；仍失败看 `work/patch` 日志 |
| `PATCH_OR_FLASH_FAILED` | 一把梭时修补或刷写失败 | 先 `devices` 看卡在哪，卡 fastboot 就 `bl recover` |
| `FLASH_FAILED` | `root flash` 刷写失败 | 设备可能停在 fastboot，`bl recover --yes` 回系统 |
| `REBOOT_FAILED` | 切模式失败 | 手动长按电源键 10 秒重启后重新查设备 |
| `CONFIRM_REQUIRED` | 少了 `--yes` | 拿到用户明确同意后再加，不要自己补 |
| `INTERNAL_ERROR` | 程序内部异常（不是操作问题） | 把命令和 message 原样反馈给开发者；设备卡 fastboot 先 `bl recover --yes` |
| `NO_COMMAND` | 命令没写子命令（你漏了） | 重新执行，带上子命令，如 `doctor` |

---

## 七、表达要求

- 每一步一句人话："现在在查驱动""现在把手机重启到刷机模式，屏幕会黑 10 秒左右"。
- 不要贴原始 JSON，也不要念字段名。
- 解锁那一步按流程 ⑤d 的措辞明确告知用户，这是用户唯一需要动手的地方，漏了必然超时。
  那句话是**你组织的自然语言**，不是软件输出的文案。
- 装 APK 前必须提醒"若出现安装提示请选择安装"。
  软件只给你 `action=confirm_apk_install` 这样的结构化事件，**怎么问、怎么措辞由你决定**。
- 失败先给结论（"没刷成，但手机还是好的"），再给原因，再给下一步。
- 涉及清空数据/失去保修/不可逆时，单独成段说，不要藏在长句里。
