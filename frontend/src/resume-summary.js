export function resumeSummaryState(person) {
  if (person.resume_summary_status === 'pending') return { text: '总结中', type: 'primary' }
  if (person.resume_summary_status === 'ok') return { text: '已总结', type: 'success' }
  if (person.resume_summary_status === 'failed') return { text: '总结失败', type: 'danger' }
  if (person.resume_file) return { text: '待总结', type: 'info' }
  return { text: '未上传', type: 'info' }
}
