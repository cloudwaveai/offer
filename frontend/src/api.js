import api, { LONG_REQUEST } from './api/http'
export { getToken, setToken, clearToken } from './api/http'

// —— 接口定义 ——
export const login = (data) => api.post('/login', data)
// 采集动作已下放本地采集节点(collector/),前端不再触发采集,只展示数据
export const getCandidates = (params, options = {}) => api.get('/candidates', { ...options, params })
// 批量删除无抓取详情的候选人(detail_json 空),连带清关联数据
export const deleteCandidatesWithoutDetail = () =>
  api.delete('/candidates/without-detail')
// 黑名单/重点标记功能已移除。脏数据在采集入库时丢弃,不入库。
// 取某候选人关键字段变更历史(时间倒序)
export const getCandidateHistory = (geekId) =>
  api.get(`/candidates/${geekId}/history`)

// —— 简历库 ——
export const syncFeishu = () => api.post('/resume/sync', null, LONG_REQUEST)
// 从飞书人事补充法定姓名(增量:只补缺真名的在职员工)
export const syncRealNames = () => api.post('/resume/sync-real-names', null, LONG_REQUEST)
export const getPersons = (params, options = {}) => api.get('/resume/persons', { ...options, params })
// 取当前筛选命中的全部 person_id(跨页全选批量操作用)
export const getPersonIds = (params) => api.get('/resume/persons/ids', { params })
// 手动新增人员(飞书之外的人)
export const createPerson = (data) => api.post('/resume/persons', data)
// 查花名是否已被占用(手动添加实时校验,前端带防抖调)
export const checkPersonName = (name) =>
  api.get('/resume/persons/name-exists', { params: { name } })
// 批量导入:下载 Excel 模板(返回 blob)
export const downloadImportTemplate = () =>
  api.get('/resume/persons/import-template', { responseType: 'blob' })
// 批量导入:上传 Excel 解析预览(不入库)
export const importPreview = (formData) =>
  api.post('/resume/persons/import-preview', formData, LONG_REQUEST)
// 批量导入:确认导入勾选的行
export const importConfirm = (rows) =>
  api.post('/resume/persons/import-confirm', { rows }, LONG_REQUEST)
// 删除人员
export const deletePerson = (personId) => api.delete(`/resume/persons/${personId}`)
// 启用/禁用人员(禁用的人不进简历匹配和采集台数据匹配)
export const setPersonDisabled = (personId, disabled) =>
  api.patch(`/resume/persons/${personId}/disabled`, { disabled })
// 上传简历:multipart 表单。只保存 PDF 原件,不用长超时
export const uploadResume = (personId, formData) =>
  api.post(`/resume/persons/${personId}/upload`, formData, {
    headers: { 'Content-Type': 'multipart/form-data' },
  })
// 批量把多个人加入 AI 归纳队列。force=true 时重跑已归纳的
export const batchSummary = (personIds, force = false) =>
  api.post('/resume/summary/batch', { person_ids: personIds, force })
// 全部归纳:全库有 PDF 未总结的人一次性入归纳队列
export const summaryAll = () => api.post('/resume/summary/all')
// 终止归纳:清空归纳队列里还没开始的任务(正在归纳的那份会跑完)
export const clearSummaryQueue = () => api.post('/resume/summary/clear')
// 清除全部归纳数据:作废在途结果,人员统一退回“待总结”
export const resetAllSummaries = () => api.post('/resume/summary/reset-all')
// 触发 AI 归纳(PDF 直接交给配置的 AI,后台异步跑)
export const summarizeResume = (personId) =>
  api.post(`/resume/persons/${personId}/summarize`)
// 取 AI 归纳结果(字段定义 + 归纳数据)
export const getResumeSummary = (personId) =>
  api.get(`/resume/persons/${personId}/summary`)
// 简历预览:接口需鉴权(带 header),故拉 blob 再本地开窗,不能直接 window.open
export const fetchResumeBlob = (personId) =>
  api.get(`/resume/persons/${personId}/file`, { responseType: 'blob' })

// —— 简历暂存区(匹配绑定) ——
// 批量上传 PDF 到暂存区(FormData 多文件字段名 files)
export const uploadInbox = (formData) =>
  api.post('/resume/inbox/upload', formData, {
    headers: { 'Content-Type': 'multipart/form-data' },
  })
// 暂存列表(默认只看未绑定)
export const getInbox = (onlyUnbound = true) =>
  api.get('/resume/inbox', { params: { only_unbound: onlyUnbound } })
// 确认绑定:把某条暂存简历绑到某人员
export const bindInbox = (inboxId, personId) =>
  api.post(`/resume/inbox/${inboxId}/bind`, { person_id: personId })
// 一键绑定所有唯一匹配(目标已有旧简历的会跳过留人工确认)
export const bindUniqueInbox = () => api.post('/resume/inbox/bind-unique')
// 删除暂存记录
export const deleteInbox = (inboxId) => api.delete(`/resume/inbox/${inboxId}`)
// 清理"文件已丢失"的未绑定暂存记录(挂卷前上传随容器重建丢失的历史遗留)
export const cleanupMissingInbox = () =>
  api.post('/resume/inbox/cleanup-missing')
// 批量删除"候选人已有简历"的重复暂存记录(之前已绑过、重复传上来的多余件)
export const clearDuplicateInbox = () =>
  api.post('/resume/inbox/clear-duplicates')
// 重新匹配:拿最新人员库对未绑定暂存记录重跑匹配(更新人员后老结果会过期)
export const rematchInbox = () =>
  api.post('/resume/inbox/rematch')
// 预览暂存 PDF(拉 blob 本地开窗)
export const fetchInboxBlob = (inboxId) =>
  api.get(`/resume/inbox/${inboxId}/file`, { responseType: 'blob' })

// 下载采集节点 zip(后端现打包,只含代码+空模板,不含密钥)
export const fetchCollectorPackage = () =>
  api.get('/collector/package', { responseType: 'blob' })

// —— 采集遥控台 ——
// 下发采集任务(本地节点常驻轮询领取执行)
export const createCollectTask = (data) => api.post('/collect/tasks', data)
// 采集任务列表(轮询看进度/结果)
export const getCollectTasks = (params = {}, options = {}) => api.get('/collect/tasks', { ...options, params })
// 删除/取消一条采集任务(pending/done/failed 可删,running 不给删)
export const deleteCollectTask = (taskId) => api.delete(`/collect/tasks/${taskId}`)
// 手动终止一条卡在"采集中"的死任务(节点掉线/被停后回收)
export const cancelCollectTask = (taskId) => api.post(`/collect/tasks/${taskId}/cancel`)
// 采集节点在线状态(顶部指示灯)
export const getNodeStatus = () => api.get('/collect/status')
// 多节点管理:列出所有采集节点及在线状态(派任务选节点用)
export const getCollectNodes = (options = {}) => api.get('/collect/nodes', options)
// 某条任务采到的候选人清单(任务列表点开看)
export const getTaskCandidates = (taskId, options = {}) =>
  api.get(`/collect/tasks/${taskId}/candidates`, options)

// —— 采集↔简历库 关联匹配 ——
// 给某简历库人员找采集库候选(按命中项数量降序,人工确认)
export const matchForPerson = (personId) =>
  api.get(`/match/for-person/${personId}`)
// 给某采集候选人找简历库候选
export const matchForCandidate = (geekId) =>
  api.get(`/match/for-candidate/${encodeURIComponent(geekId)}`)
// AI 精判:对同姓候选做语义判定(档位/分/理由+重排)。点按钮才调,较慢。
// 默认走缓存(判过且画像没变直接读,省 token);force=true 无视缓存强制重判。
export const aiMatchForPerson = (personId, force = false) =>
  api.post(`/match/ai-for-person/${personId}`, null, { ...LONG_REQUEST, params: { force } })
export const aiMatchForCandidate = (geekId, force = false) =>
  api.post(`/match/ai-for-candidate/${encodeURIComponent(geekId)}`, null, { ...LONG_REQUEST, params: { force } })
// 比对:一对(采集候选人, 简历库人员)的锚点对照 + 两边完整信息
export const matchCompare = (geekId, personId) =>
  api.get('/match/compare', { params: { geek_id: geekId, person_id: personId } })
// 确认关联
export const createLink = (data) => api.post('/match/link', data)
// 解除关联(axios delete 带 body 用 data 字段)
export const deleteLink = (data) => api.delete('/match/link', { data })
// 查看某简历库人员已关联的采集候选人
export const linkedOfPerson = (personId) =>
  api.get(`/match/linked-of-person/${personId}`)
// 查看某采集候选人已关联的简历库人员
export const linkedOfCandidate = (geekId) =>
  api.get(`/match/linked-of-candidate/${encodeURIComponent(geekId)}`)
// 泄密校验:查某人员所有关联校验结果(聚合)
export const getLeakChecksByPerson = (personId) =>
  api.get(`/leak/check-by-person/${personId}`)
// 泄密校验:手动重新校验(give geek_id+person_id)
export const recheckLeak = (data) => api.post('/leak/recheck', data)

// —— 企业岗位监控 ——
// 关注的企业列表(按企业聚合,一企业一行,带已开分类)
export const getWatchBrands = (options = {}) => api.get('/company/brands', options)
// 加关注企业:{ brand_id, brand_name, note }(不含职类,职类靠探测后勾选)
export const addCompanyWatch = (data) => api.post('/company/watch', data)
// 设置某企业开启监控哪些职类(勾选后同步):codes=职类code数组
export const setBrandPositionsWatch = (brandId, codes) =>
  api.put(`/company/${encodeURIComponent(brandId)}/positions/watch`, { codes })
// 取消关注整个企业(删该企业所有轨道)。走请求体传 brand_id,
// 兼容含特殊字符(/?#)的脏 brand_id——那种走路径参数会 404 删不掉。
export const deleteBrandWatch = (brandId) =>
  api.post('/company/brand/delete', { brand_id: brandId })
// 某企业某轨道的岗位变动(新增/下架/改动)+ 当前在招岗位
export const getCompanyChanges = (brandId, positionLv1 = '') =>
  api.get(`/company/${encodeURIComponent(brandId)}/changes`, {
    params: { position_lv1: positionLv1 },
  })
// 某企业某轨道的【完整变动历史】:每次采集相对上次的变动,最新在前,可往回翻。
export const getCompanyChangeHistory = (brandId, positionLv1 = '') =>
  api.get(`/company/${encodeURIComponent(brandId)}/change-history`, {
    params: { position_lv1: positionLv1 },
  })
// 某企业的真实职位分类(带每类岗位数),加关注选职类用。没采过返回空。
export const getBrandPositions = (brandId, options = {}) =>
  api.get(`/company/${encodeURIComponent(brandId)}/positions`, options)
// 某企业某轨道最近一批的完整在招岗位(岗位专页用,字段比 changes 全)。
// 列表只带 has_jd 标记,JD 正文点开某行时单独调 getCompanyJobJd 取。
export const getCompanyJobs = (brandId, positionLv1 = '', options = {}) =>
  api.get(`/company/${encodeURIComponent(brandId)}/jobs`, {
    ...options,
    params: { position_lv1: positionLv1 },
  })
// 取单个岗位 JD 正文(点开展开行时按需调,避免列表全量带 JD 文本)
export const getCompanyJobJd = (brandId, jobId, options = {}) =>
  api.get(`/company/${encodeURIComponent(brandId)}/job_jd`, {
    ...options,
    params: { job_id: jobId },
  })
// 只读取已关联的多维表格链接(没导出过则 url 为空),不建表
export const getExportTableUrl = (brandId, options = {}) =>
  api.get(`/company/${encodeURIComponent(brandId)}/export-jobs/table-url`, options)

// —— 企业监控 · 自动采集调度 ——
// 读自动采集配置 + 下次运行时间
export const getCompanySchedule = () => api.get('/company/schedule/config')
// 存自动采集配置(存库+重载调度器,改频率立即生效)
export const saveCompanySchedule = (config) =>
  api.put('/company/schedule/config', config)
// 立即跑一轮:遍历所有关注企业的已开分类轨道下发采集任务
export const runCompanyScheduleNow = () => api.post('/company/schedule/run-now')
// 自动采集仪表盘概况数字
export const getScheduleOverview = (options = {}) => api.get('/company/schedule/overview', options)

// —— 候选人 search 线 · 定时采集调度 + 搜索方案 ——
// 读定时采集配置 + 下次运行时间
export const getSearchSchedule = () => api.get('/search/schedule/config')
// 存定时采集配置(存库+重载调度器)
export const saveSearchSchedule = (config) =>
  api.put('/search/schedule/config', config)
// 立即跑一轮:遍历启用的搜索方案下发 search 任务
export const runSearchScheduleNow = () => api.post('/search/schedule/run-now')
// 定时采集概况数字
export const getSearchScheduleOverview = (options = {}) => api.get('/search/schedule/overview', options)
// 搜索方案 CRUD
export const getSearchPlans = () => api.get('/search/plans')
export const createSearchPlan = (data) => api.post('/search/plans', data)
export const updateSearchPlan = (planId, data) =>
  api.put(`/search/plans/${planId}`, data)
export const deleteSearchPlan = (planId) => api.delete(`/search/plans/${planId}`)
// 所有历史周变动文档(最新周在前),独立「变动文档」页用
export const getWeekDocs = () => api.get('/company/schedule/docs')
// 群播报历史记录
export const getBroadcastLogs = () => api.get('/company/broadcast/logs')
// 重发某条历史播报
export const resendBroadcast = (logId) =>
  api.post(`/company/broadcast/logs/${logId}/resend`)
// 测试发送一条到当前配置的目标群
export const testBroadcast = () => api.post('/company/broadcast/test')
// 实时拉机器人当前所在的飞书群(退了的群不会返回),供勾选播报目标
export const getBotChats = () => api.get('/company/broadcast/chats')

export default api
