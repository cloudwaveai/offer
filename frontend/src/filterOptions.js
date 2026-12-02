// 采集筛选维度选项(与后端 crawler/filters.py FILTER_GROUPS 保持一致)。
// 单选维度用 el-select,多选(院校)用 el-checkbox-group。
// 修改选项时必须同步后端,否则后端会当非法选项丢弃。

export const SINGLE_FILTERS = [
  { key: 'degree', label: '学历要求', options: ['本科及以上', '硕士及以上', '博士'] },
  {
    key: 'experience', label: '经验要求',
    options: ['在校/应届', '25年毕业', '26年毕业', '26年后毕业', '1-3年', '3-5年', '5-10年'],
  },
  { key: 'age', label: '年龄要求', options: ['20-25', '25-30', '30-35', '35-40', '40-50', '50以上'] },
  { key: 'gender', label: '性别要求', options: ['男', '女'] },
  {
    key: 'active', label: '活跃度',
    options: ['刚刚活跃', '今日活跃', '3日内活跃', '近一周活跃', '近一个月活跃'],
  },
  { key: 'job_hop', label: '跳槽频率', options: ['5年少于3份', '时间≥1年'] },
  {
    key: 'apply_status', label: '求职状态',
    options: ['离职-随时到岗', '在职-暂不考虑', '在职-考虑机会', '在职-月内到岗'],
  },
  {
    key: 'job_require', label: '职位要求',
    options: ['仅从事过此职位', '最近从事此职位', '牛人期望此职位'],
  },
]

// 院校要求:多选
export const SCHOOL_OPTIONS = ['统招本科', '双一流院校', '211院校', '985院校', '留学生', 'QS 100', 'QS 500']
