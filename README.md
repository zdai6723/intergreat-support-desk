# INTERGREAT 客服工作台

面向 INTERGREAT 美区 TikTok Shop 的内部客服系统。可查看买家会话、订单和物流，维护商品知识库、工单与员工账号，并据此生成客服回复草稿。

仓库提供工作台源码与模拟数据。在接入正式店铺前，请由公司管理员通过内部渠道交接店铺授权和需要迁移的业务资料。

## 在本机预览

用 Linux 或 macOS 的 Python 3.12 或更高版本运行。工作台预览使用 Python 标准库，数据库文件为 `demo.sqlite3`，示例会话来自模拟数据。

~~~sh
cd intergreat-support-desk
SUPPORT_DESK_MODE=demo SUPPORT_DESK_PREVIEW=1 \
  python3.12 app.py serve --port 8765
~~~

打开 [本机预览](http://127.0.0.1:8765/)，点「直接体验演示」，即可浏览示例会话和尝试生成草稿。

## 给员工部署

1. 在公司控制的 Linux 或 macOS 主机部署，给工作台进程分配专用系统账号。用 [环境配置示例](.env.example) 创建权限受控的配置文件，并用进程管理器加载。将 `SUPPORT_DESK_ORIGIN` 改为员工实际访问的 HTTPS 地址，创建由服务账号读写的本机持久化目录。
2. 由店铺管理员提供适用于 INTERGREAT 美区店的 TikTok Shop 授权文件，存到 `INTERGREAT_TIKTOK_CREDENTIALS_FILE` 指定的位置。文件须由服务账号持有，权限为 `0600`，令牌续期也需要服务账号能在其父目录写入。店铺授权请使用客服所需权限。如需读取订单和物流，另核对当前授权范围。该 API 客户端固定使用 INTERGREAT 美区店，OAuth 操作见 [TikTok 接入说明](intergreat-tiktok-mcp/README.md)。
3. 以服务账号加载相同的正式环境变量，在终端创建第一个工作台管理员，再启动 WSGI 服务。以下使用 Gunicorn 和同一主机的反向代理。

   ~~~sh
   python3.12 -m venv .venv
   .venv/bin/python -m pip install gunicorn
   cd intergreat-support-desk
   ../.venv/bin/python app.py create-admin
   ../.venv/bin/gunicorn --bind 127.0.0.1:8766 --workers 1 \
     --worker-class gthread --threads 8 'app:create_app()'
   ~~~

4. 由 HTTPS 反向代理把工作台地址转到 `127.0.0.1:8766`，保留浏览器发送的原始 `Host`。例如，Nginx 在已配置证书的站点内使用以下规则。根据公司网络要求限制可访问范围。

   ~~~nginx
   location / {
       proxy_pass http://127.0.0.1:8766;
       proxy_set_header Host $http_host;
       proxy_set_header X-Forwarded-Proto $scheme;
       proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
       proxy_read_timeout 120s;
   }
   ~~~

5. 如需使用 AI 草稿或翻译，在同一主机运行 Ollama 并加载模型，将已安装的模型名填入 `SUPPORT_DESK_OLLAMA_MODEL`。工作台固定连接本机 `127.0.0.1:11434`。首次验收时保持 `SUPPORT_DESK_ENABLE_SEND=0`，登录核对店铺、会话、订单和知识库。正式发消息功能由公司管理员按业务流程另行开启。

## 迁移数据

正式工作台使用 `SUPPORT_DESK_DATA_DIR/live.sqlite3`。新环境可新建管理员并导入已审核的商品与知识快照，或由有权限的管理员从现有环境迁移数据库，并将账号、审计记录和业务资料按公司要求保管。确认导入目标后，以服务账号执行下方命令。

~~~sh
cd intergreat-support-desk
../.venv/bin/python import_knowledge.py \
  --db /var/lib/intergreat-support-desk/live.sqlite3 \
  /srv/intergreat/import/catalog.json /srv/intergreat/import/knowledge.json
~~~

「买家订单」使用有授权的 TikTok Shop 接口查询。退货退款、取消订单和部分官方客服绩效使用可选的运营快照，部署位置见 [业务快照说明](intergreat-support-desk/knowledge/README.md)。

## 目录结构

- `intergreat-support-desk/` 包含 WSGI 应用、浏览器界面、知识导入工具和模拟数据。
- `intergreat-tiktok-mcp/` 包含两个组件共用的 TikTok Shop 客户端和可选的 MCP 接入。保留两个同级目录，工作台会从兄弟目录加载客户端。
