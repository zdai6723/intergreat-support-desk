# INTERGREAT 买家客服 MCP

本地 MCP 仅用于 INTERGREAT 美区店铺。工具 `check_authorization` 使用只读接口检查店铺授权，可传入已有买家会话 ID 检查客服权限。工具 `send_buyer_reply` 在用户明确确认后，向已有买家会话发送一条纯文本回复。

## 配置 Open API 凭据

在 TikTok Shop Partner Center 为应用开通 Customer Service（`seller.customer_service`），并让 INTERGREAT 美区店铺授权该应用。准备该应用的 App Key 和 App Secret。

新接入可用本机 OAuth 表单。将私有应用的回调设为 `http://localhost:17840/`，然后在本目录运行以下命令。应用具有 Shop Authorized Information（`seller.authorization.info`）时，可通过店铺列表核验授权。

```sh
.venv/bin/python oauth_setup.py
```

应用只有客服权限时，使用 `--conversation-id` 指定已独立核对的 INTERGREAT 美区买家会话，并用 `--shop-cipher-stdin` 从标准输入读入该店铺的 `shop_cipher`。店铺列表拒绝访问时，程序直接调用客服接口核对指定会话。

打开命令显示的本机页面，填写应用凭据并使用页面生成的链接完成授权。程序把 TikTok 返回的令牌暂存在权限为 `0600` 的本机文件里，并在只读验证成功后启用。如果验证遇到临时错误，可以运行 `.venv/bin/python oauth_setup.py --retry-pending` 再试一次。该命令复用暂存的凭据。

已有卖家 access token 时，也可以在终端手动录入。凭据输入时不会回显，文件保存在用户配置目录，文件权限为 `0600`。

```sh
.venv/bin/python mcp_server.py --configure
```

配置完成后，在 Codex 运行 `check_authorization`。该检查不会发送消息。OAuth 凭据包含有效的刷新令牌时，MCP 会在访问令牌到期后自动更新。手动录入的访问令牌到期后，可重新运行配置命令。

发送成功时，工具返回 TikTok 的 `message_id`。如果发送结果未知，先查看会话确认结果，再决定是否重试。

[TikTok Shop 授权文档](https://partner.tiktokshop.com/docv2/page/authorization-overview-202407) · [发送消息 API](https://partner.tiktokshop.com/docv2/page/send-message)
