> 接管后的模块拆解、当前鉴权状态和双 GitHub 仓库同步方式，见 [源码拆解与同步](docs/源码拆解与同步.md)。以下保留原项目说明。

# BOSS 招聘候选人筛选

Vue3 + Element Plus + FastAPI + MySQL 的最小实现。通过 Playwright 驱动浏览器,
拦截 BOSS 直聘招聘者端的搜索接口响应,抓取候选人并入库,前端支持筛选查看。

## 目录结构

```
offer/
├── backend/            # FastAPI 后端
│   ├── app/
│   │   ├── config.py       # .env 配置
│   │   ├── database.py     # 自动建库建表
│   │   ├── models.py       # 候选人 ORM
│   │   ├── schemas.py      # 请求/响应
│   │   ├── crud.py         # 入库与查询
│   │   ├── main.py         # 路由入口
│   │   └── crawler/        # Playwright 爬取 + 解析
│   ├── requirements.txt
│   └── .env                # 改这里的 DB_PASSWORD
└── frontend/           # Vue3 前端
```

## 启动

### 后端

```bash
cd backend
pip install -r requirements.txt
python -m playwright install chromium   # 首次需装浏览器内核
# 编辑 .env,填写 MySQL 密码
uvicorn app.main:app --reload --port 8000
```

### 前端

```bash
cd frontend
npm install
npm run dev
```

打开 http://localhost:5173

## 使用流程

1. 首次点击"打开浏览器登录",在弹出的 Chromium 里扫码登录 BOSS(cookie 会持久化到 `backend/browser_data`)。
2. 回到页面点"刷新登录状态",显示"已登录"即可。
3. 输入关键词(如 `Python 后端`)、城市编码、页数,点"开始爬取"。
4. 抓取结果自动入库,下方表格可按学历/城市/关键词筛选。

## 说明

- 城市编码:`100010`=全国,`101010100`=北京,`101020100`=上海(BOSS 内部编码)。
- 爬取用有头浏览器(headless=False),更稳且方便扫码,运行时会弹出窗口。
- 解析器用"深度遍历找候选人数组"的方式兜底,BOSS 改接口结构也能扛一部分。
- 若抓不到数据:确认已登录、搜索页能正常打开;BOSS 风控较严,勿高频抓取。
