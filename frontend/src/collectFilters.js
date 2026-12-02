// 采集筛选维度定义:采集台表单据此动态渲染下拉。
//
// 选项枚举与 collector/crawler/filters.py 的 FILTER_GROUPS 一一对应(那份是采集节点
// 侧的权威校验源:normalize_conditions 会把非法/未知选项丢弃)。这里只是给网页选的清单,
// 增删维度或选项时,两处要一起改(key、options 保持一致)。
//
// multi=true 的维度(院校)用多选,值是数组;其余单选,值是字符串。
export const FILTER_DIMENSIONS = [
  {
    key: 'degree', label: '学历要求', multi: false,
    options: ['本科及以上', '硕士及以上', '博士'],
  },
  {
    key: 'school', label: '院校要求', multi: true,
    options: ['统招本科', '双一流院校', '211院校', '985院校', '留学生', 'QS 100', 'QS 500'],
  },
  {
    key: 'experience', label: '经验要求', multi: false,
    options: ['在校/应届', '25年毕业', '26年毕业', '26年后毕业', '1-3年', '3-5年', '5-10年'],
  },
  {
    key: 'age', label: '年龄要求', multi: false,
    options: ['20-25', '25-30', '30-35', '35-40', '40-50', '50以上'],
  },
  {
    key: 'gender', label: '性别要求', multi: false,
    options: ['男', '女'],
  },
  {
    key: 'active', label: '活跃度', multi: false,
    options: ['刚刚活跃', '今日活跃', '3日内活跃', '近一周活跃', '近一个月活跃'],
  },
  {
    key: 'job_hop', label: '跳槽频率', multi: false,
    options: ['5年少于3份', '时间≥1年'],
  },
  {
    key: 'apply_status', label: '求职状态', multi: false,
    options: ['离职-随时到岗', '在职-暂不考虑', '在职-考虑机会', '在职-月内到岗'],
  },
  {
    key: 'job_require', label: '职位要求', multi: false,
    options: ['仅从事过此职位', '最近从事此职位', '牛人期望此职位'],
  },
]

// 表单筛选字段的初始空值:多选给 [],单选给 ''
export function emptyFilters() {
  const out = {}
  for (const d of FILTER_DIMENSIONS) out[d.key] = d.multi ? [] : ''
  return out
}
