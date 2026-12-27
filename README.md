# BiliClashRelay

B 站番剧播放地址的本地中继。浏览器通过油猴脚本把番剧播放地址请求发到本机 `127.0.0.1:7899`，中继借助路由器上的 Clash/mihomo 专用策略组和 `23459` listener 访问 `api.bilibili.com`，再把拿到的播放数据交回页面，由 B 站自己的播放器播放。

这套工具由三部分组成：

- 本机中继：`bili_relay.py`，Python 3.9+，使用标准库
- 浏览器脚本：`bilibili-unblock-clash.user.js`，处理播放地址 API 请求与 SSR 播放数据
- Clash：专用策略组 `📺 Bilibili API Unlock` 与 listener `23459`

页面播放器、选集、CDN、评论、广告、字幕、登录与设置继续沿用 B 站原页面。脚本跟随 B 站“自动开播”设置，地区出口由中继控制。

- 原有「📺 Bilibili」策略组照常使用，中继操作新建的「📺 Bilibili API Unlock」
- 上游请求走常规 HTTPS 代理，浏览器证书校验照常
- 中继监听 `127.0.0.1:7899`，控制接口带本地 token
- Windows 启动器提供控制台运行、后台运行、开机自启

## 文件说明

| 文件 | 作用 |
| --- | --- |
| `bili_relay.py` | 中继服务本体（Python 3.9+，仅标准库） |
| `bili_relay_config.json` | 中继配置（Clash 控制器、专用策略组、节点映射、代理端口） |
| `bili_relay_ui.html` | 状态页（http://127.0.0.1:7899/） |
| `bili_relay.bat` | 启动器菜单 |
| `bilibili-unblock-clash.user.js` | 油猴脚本：处理播放地址 API 与 SSR 播放数据 |
| `python_embed\` | 项目自带的 Python 3.9 嵌入式运行时 |
| `bili_relay.log` | 运行日志（启动后生成） |
| `bili_relay.pid` | 后台进程 PID 与本地控制 token（运行后生成） |

## Clash 前置条件

Clash 侧需要准备好：

- 策略组 `📺 Bilibili API Unlock`，类型为 Selector，节点列表里有香港、台湾、新加坡和 `DIRECT`
- listener `23459`，`proxy` 指向这个专用策略组
- 这段 listener 配置写入运行时基础配置，位置与 `mixed-port`、`redir-port` 同级

~~~yaml
listeners:
  - name: bilibili-unlock
    type: mixed
    port: 23459
    listen: 0.0.0.0
    udp: false
    proxy: 📺 Bilibili API Unlock
~~~

Merlin 上的 mihomo 插件从运行时基础配置读取 `listeners`，上面这段就放在这个位置。原来的「📺 Bilibili」策略组和 `GEOSITE,bilibili → 📺 Bilibili` 规则照常工作。

## 启动

双击 `bili_relay.bat`，按菜单选择：

~~~text
1: run in console                              控制台运行
2: run in background and add to startup folder 后台运行并加入开机自启
3: open startup folder                         打开启动文件夹
4: open relay status page                      打开状态页
5: edit config                                 编辑配置
6: open log                                    打开日志
7: stop background relay                       停止后台中继
8: remove from startup                         移除开机自启
~~~

第一次使用选 1，确认启动信息；运行正常后选 2。状态页地址：http://127.0.0.1:7899/ 。后台自启文件：`%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\BiliClashRelay.vbs`。

启动器使用项目自带的 `python_embed\python.exe`。

## 油猴脚本

1. 停用原来的「解除B站区域限制」脚本。
2. 安装或更新 `bilibili-unblock-clash.user.js` 到 1.0。
3. 脚本顶部 `RELAY` 默认为 `http://127.0.0.1:7899`；中继换端口时同步改这里。
4. 打开受限番剧。Chrome 首次会询问本地网络访问，点允许；站点权限里也可以修改。
5. 安装或更新后刷新番剧页。

脚本处理以下内容：

- 页面发往 `api.bilibili.com` 的 `/pgc/player/web/playurl`、`/pgc/player/web/v2/playurl` 请求改发到本地中继，按需附上 `area` 和 `access_key`
- 页面把 SSR 播放数据直接内嵌在 HTML 里时，读取 `window.__playinfo__`，向中继换取播放地址，再通过现有播放器的 `updateRequestConfig` / `reload` 加载
- 选集时让页面整页加载新一集，新一集重新走上述流程
- B 站“自动开播”开启时照常自动播放；关闭时加载完成后保持暂停
- 解析播放地址期间，暂时隐藏页面自带的地区限制提示；解析结束后移除隐藏，解析失败时该提示重新出现
- `access_key` 取自 localStorage，随中继请求一同附上

页面播放器、选集、评论、广告、字幕、登录与设置沿用 B 站原页面。脚本的工作范围是播放地址 API 与 SSR 播放数据。

## 地区选择

页面标题带“僅限港澳”时使用 `hk`，带“僅限台灣”时使用 `tw`，带“仅限东南亚”或“泰国”时使用 `th`；其余标题使用默认节点。

页面自己发起的播放地址请求按标题提示选择地区；SSR 路径依次尝试提示地区、默认、大陆、泰国、香港、台湾，直到中继返回可播放的 DASH。

默认映射：

| area | 节点 |
| --- | --- |
| default / tw | 🇹🇼 台湾节点 |
| hk | 🇭🇰 香港节点 |
| th / sg | 🇸🇬 新加坡节点 |
| cn | DIRECT |

`th` 使用新加坡节点；订阅里有泰国节点时，改 `clash.nodes.th` 即可。

想手动控制出口：把 `clash.auto_select_node` 设为 `false`，然后在 Clash 面板里切换「📺 Bilibili API Unlock」的节点。中继继续按 `proxy.url` 和 `area` 转发。

## 配置

`bili_relay_config.json` 控制监听地址、Clash 控制器、专用策略组、节点映射和上游代理：

~~~json
{
  "listen": { "host": "127.0.0.1", "port": 7899 },
  "upstream_base": "https://api.bilibili.com",
  "proxy": {
    "url": "http://192.168.50.1:23459",
    "timeout_sec": 30
  },
  "clash": {
    "api": "http://192.168.50.1:9990",
    "secret": "<你的 Clash 控制器 secret>",
    "group": "📺 Bilibili API Unlock",
    "auto_select_node": true,
    "restore_selection": true,
    "protected_groups": ["📺 Bilibili"],
    "nodes": {
      "default": "🇹🇼 台湾节点",
      "tw": "🇹🇼 台湾节点",
      "hk": "🇭🇰 香港节点",
      "sg": "🇸🇬 新加坡节点",
      "th": "🇸🇬 新加坡节点",
      "cn": "DIRECT"
    }
  },
  "verify_upstream_tls": true,
  "log_level": "INFO"
}
~~~

- `proxy.url`：路由器 listener 的 HTTP 代理地址，目标指向绑定专用策略组的 23459 listener
- `clash.api` / `secret`：mihomo 外部控制器，`auto_select_node` 为 true 时使用
- `clash.group`：中继使用的专用策略组
- `clash.protected_groups`：保护名单，里面的组在切换前会通过校验
- `clash.restore_selection`：每次请求后恢复原节点选择
- `listen.port`：状态页和脚本的端口；改这里时同步修改脚本顶部的 `RELAY`
- `verify_upstream_tls`：保持 `true`，走系统根证书校验

`bili_relay_config.json` 里含控制器 `secret`，请自己保管。

## 状态页与日志

- 状态页：http://127.0.0.1:7899/
  - 显示监听地址、专用策略组当前节点、出口代理地址
  - 可测试默认、香港、台湾、新加坡和大陆出口，查看 B 站返回的地区
  - 显示最近 40 条 API 请求的路径、状态和耗时；query 参数省略
- 日志：`bili_relay.log`，按 2MB 轮转，保留 3 份
- 自启文件：`%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\BiliClashRelay.vbs`

## 常见问题

**7899 端口被占用**
改 `bili_relay_config.json` 的 `listen.port`，同时修改用户脚本顶部的 `RELAY`，再重启中继。

**状态页测试显示 CN**
1. 检查路由器 listener `23459` 的 `proxy` 绑定到 `📺 Bilibili API Unlock`
2. 检查配置里的 `proxy.url` 和 `clash.group` 对应一致
3. 检查专用组节点列表包含配置里写的节点名称
4. 查看日志里的 `选择节点失败` 或 `REQ` 行

**播放仍受限**
- 先在状态页点香港、台湾测试，确认返回地区
- 确认油猴脚本版本为 1.0 或更高
- 确认 B 站站点权限和 Chrome 本地网络权限为允许
- 打开 `bili_relay.log`，确认有请求记录与状态码；日志空时检查权限和脚本版本

**页面提示“大会员专享限制”**
这是 B 站账号权益校验。使用带大会员权益的账号，并确认 localStorage 里有可用的 `access_key`；脚本会把它附在发给中继的请求上。中继负责地区出口，会员和付费权益由 B 站按账号状态判断。

**关闭自动开播后视频仍自动播放**
1.0 在 SSR 数据修正的 `reload` 完成后按原设置暂停。

**切换集后画面停在上一集**
1.0 在切换剧集时整页加载新一集，新一集重新走 SSR 和中继流程。

**开头闪现版权提示**
1.0 在解析期间隐藏提示面板，解析结束后移除隐藏。

**改用手动切节点**
把 `clash.auto_select_node` 设为 `false`，在 Clash 面板里选择「📺 Bilibili API Unlock」的节点。

## 工作流程

普通播放地址请求：

1. 页面发起 `api.bilibili.com` 的 PGC playurl 请求
2. 油猴脚本把请求改发到 `http://127.0.0.1:7899`，附上地区提示
3. 中继读取 `area`，把专用策略组切到对应节点
4. 请求经 `192.168.50.1:23459` listener 发往 `api.bilibili.com`
5. 中继恢复原节点，把响应交回页面

SSR 直出数据：

1. 页面把播放地址数据内嵌在 HTML 中，油猴脚本读取 `window.__playinfo__`
2. 数据处于地区受限状态时，脚本向中继请求播放地址
3. 中继返回可用的 DASH 数据，脚本更新现有播放器并触发 `reload`
4. 页面播放器加载新数据；选区、评论和其他页面内容继续由 B 站页面处理

整个链路使用常规 HTTPS 代理，浏览器与系统证书校验照常工作。页面播放器、选集、CDN、评论、广告、字幕、登录和设置沿用 B 站原页面；中继操作的策略组是新建的「📺 Bilibili API Unlock」。
