"""飞书自建应用对接:拉取通讯录部门与人员。

用法:配置好 .env 里的 FEISHU_APP_ID / FEISHU_APP_SECRET 后,
调用 sync_users() 遍历全部部门下的用户,返回可直接 upsert 的 dict 列表。

凭证只从 settings(即 .env)读取,绝不硬编码。tenant_access_token 有 ~2h 有效期,做进程内缓存。
"""
import time
import httpx

from .config import settings


# —— token 缓存(进程内,避免高频请求 token 接口)——
_token_cache = {"token": "", "expire_at": 0.0}


def _base() -> str:
    return settings.feishu_base_url.rstrip("/")


def get_tenant_token() -> str:
    """获取 tenant_access_token,带缓存。提前 5 分钟过期以留余量。"""
    now = time.time()
    if _token_cache["token"] and now < _token_cache["expire_at"]:
        return _token_cache["token"]

    if not settings.feishu_app_id or not settings.feishu_app_secret:
        raise RuntimeError("未配置 FEISHU_APP_ID / FEISHU_APP_SECRET,请先在 .env 填写")

    url = f"{_base()}/open-apis/auth/v3/tenant_access_token/internal"
    payload = {"app_id": settings.feishu_app_id, "app_secret": settings.feishu_app_secret}
    with httpx.Client(timeout=15) as client:
        resp = client.post(url, json=payload)
        data = resp.json()
    if data.get("code") != 0:
        raise RuntimeError(f"获取飞书 token 失败: {data.get('code')} {data.get('msg')}")

    token = data["tenant_access_token"]
    expire = data.get("expire", 7200)
    _token_cache["token"] = token
    _token_cache["expire_at"] = now + max(expire - 300, 60)
    return token


def _auth_headers() -> dict:
    return {"Authorization": f"Bearer {get_tenant_token()}"}


def list_departments() -> dict[str, str]:
    """获取全部子部门的 {open_department_id: 部门名称} 映射。用 v3 children 从根递归遍历。

    通讯录人员挂在各部门下,先拿到所有部门(id+名称),再逐部门拉人。
    人员对象里的 department_ids 存的是部门 id,要靠这份映射翻译成可读的部门名称。
    注意:飞书 children 接口返回的部门标识字段是 open_department_id(以 od- 开头),
    不是 department_id;统一用 open_department_id 才能拿全子部门。
    根部门用特殊值 '0' 表示,fetch_child=true 让根一次性返回全部后代部门。
    """
    id2name: dict[str, str] = {}
    to_visit = ["0"]
    url = f"{_base()}/open-apis/contact/v3/departments/{{}}/children"
    with httpx.Client(timeout=15, headers=_auth_headers()) as client:
        while to_visit:
            parent = to_visit.pop()
            page_token = ""
            while True:
                # fetch_child=true:直接返回该节点下所有层级的子部门,减少递归请求
                params = {"page_size": 50, "fetch_child": "true",
                          "department_id_type": "open_department_id"}
                if page_token:
                    params["page_token"] = page_token
                resp = client.get(url.format(parent), params=params)
                data = resp.json()
                if data.get("code") != 0:
                    # 单个部门 children 拉取失败(常见:缺部门读取权限)。
                    # 打印出来便于排查,忽略单点失败继续遍历其他部门。
                    print(f"[feishu] 部门 {parent} children 失败: "
                          f"code={data.get('code')} msg={data.get('msg')}")
                    break
                for d in data.get("data", {}).get("items", []):
                    did = d.get("open_department_id")
                    if did and did not in id2name:
                        id2name[did] = d.get("name", "") or ""
                if data.get("data", {}).get("has_more"):
                    page_token = data["data"].get("page_token", "")
                else:
                    break
    return id2name


def list_department_ids() -> list[str]:
    """获取全部子部门的 open_department_id 列表(向后兼容,基于 list_departments)。"""
    return list(list_departments().keys())


def list_users_of_department(dept_id: str) -> list[dict]:
    """拉取单个部门下的用户(分页),返回原始 user dict 列表。"""
    users: list[dict] = []
    url = f"{_base()}/open-apis/contact/v3/users"
    page_token = ""
    with httpx.Client(timeout=15, headers=_auth_headers()) as client:
        while True:
            # department_id 传的是 open_department_id,需声明 department_id_type 一致
            params = {"department_id": dept_id, "page_size": 50,
                      "user_id_type": "open_id",
                      "department_id_type": "open_department_id"}
            if page_token:
                params["page_token"] = page_token
            resp = client.get(url, params=params)
            data = resp.json()
            if data.get("code") != 0:
                break
            users.extend(data.get("data", {}).get("items", []))
            if data.get("data", {}).get("has_more"):
                page_token = data["data"].get("page_token", "")
            else:
                break
    return users


def _to_person(u: dict, id2name: dict[str, str] | None = None) -> dict:
    """把飞书 user 结构映射为 Person 表字段。

    department_ids 存的是部门 id(od- 开头),用 id2name 翻译成可读的部门名称;
    一人多部门用逗号连接。翻译不到的 id(如根部门)跳过,不把裸 id 塞进部门字段。
    """
    id2name = id2name or {}
    dept_ids = u.get("department_ids") or []
    if isinstance(dept_ids, list):
        names = [id2name.get(d, "") for d in dept_ids]
        dept_str = ",".join(n for n in names if n)   # 只留翻译出名字的
    else:
        dept_str = ""
    return {
        "open_id": u.get("open_id", ""),
        "name": u.get("name", ""),
        "mobile": u.get("mobile", ""),
        "email": u.get("email", "") or u.get("enterprise_email", ""),
        "department": dept_str,
        "avatar": (u.get("avatar") or {}).get("avatar_240", ""),
        "source": "feishu",
    }


def sync_users() -> list[dict]:
    """遍历全部部门,去重后返回可 upsert 的 person dict 列表(按 open_id 去重)。

    先取一份 {部门id: 名称} 映射,遍历人员时把 department_ids 翻译成部门名称。
    """
    id2name = list_departments()   # 部门 id→名称,供翻译人员所属部门
    seen: dict[str, dict] = {}
    # 根部门 '0' 也要拉:直属根部门(不在任何子部门里)的人只能从这里拿到
    all_depts = ["0"] + list(id2name.keys())
    for dept_id in all_depts:
        for u in list_users_of_department(dept_id):
            oid = u.get("open_id")
            if not oid or oid in seen:
                continue
            seen[oid] = _to_person(u, id2name)
    return list(seen.values())


# —— 法定姓名(飞书人事 CoreHR)——
# 重要发现(已实测):CoreHR employees/search 返回的 employment_id 就是通讯录 open_id
# (同一个 ou_ 开头的值),所以真名可直接按 open_id 关联回 Person 表,零转换成本。
# 坑:fields 里必须写"带子路径"的字段名 person_info.legal_name,只写顶层 person_info 会被忽略。

def _pick_legal_name(person_info: dict | None) -> str:
    """从 CoreHR person_info 里按优先级取法定姓名。

    1) 顶层 legal_name 有值直接用
    2) 否则从 name_list 里找 name_type.enum_name == 'legal_name' 的那条
    HR 未维护法定姓名的人会返回空字符串。
    """
    if not person_info:
        return ""
    if person_info.get("legal_name"):
        return person_info["legal_name"].strip()
    for n in person_info.get("name_list") or []:
        if (n.get("name_type") or {}).get("enum_name") == "legal_name":
            v = n.get("custom_local_name") or n.get("display_name_local_script") or ""
            if v:
                return v.strip()
    return ""


def fetch_legal_names(only_open_ids: set[str] | None = None) -> dict[str, str]:
    """拉取在职员工的法定姓名,返回 {open_id: real_name} 映射(只含拿到真名的)。

    only_open_ids 非空时,只保留这批 open_id 的结果(用于增量:仅补库里缺真名的人)。
    分页批量接口(每页100),不是逐个查询;全量约500人几秒完成。
    """
    result: dict[str, str] = {}
    url = f"{_base()}/open-apis/corehr/v2/employees/search"
    body = {"fields": ["person_info.legal_name", "person_info.name_list"]}
    page_token = ""
    with httpx.Client(timeout=30, headers=_auth_headers()) as client:
        while True:
            params = {"page_size": 100}
            if page_token:
                params["page_token"] = page_token
            resp = client.post(url, params=params, json=body)
            data = resp.json()
            if data.get("code") != 0:
                print(f"[feishu] CoreHR 拉真名失败: "
                      f"code={data.get('code')} msg={data.get('msg')}")
                break
            for it in data.get("data", {}).get("items", []):
                # employment_id 即通讯录 open_id
                oid = it.get("employment_id")
                if not oid:
                    continue
                if only_open_ids is not None and oid not in only_open_ids:
                    continue
                name = _pick_legal_name(it.get("person_info"))
                if name:
                    result[oid] = name
            if data.get("data", {}).get("has_more"):
                page_token = data["data"].get("page_token", "")
            else:
                break
    return result
