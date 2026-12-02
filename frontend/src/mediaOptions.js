export function collectionOptions(platform, options = {}) {
  if (platform !== 'baidu') return { ...options }
  const { max_items, max_scrolls, sort, publish_time, duration, scope, content_type, ...rest } = options
  return { ...rest, max_pages: options.max_pages ?? (max_scrolls == null ? 1 : max_scrolls + 1),
    strict_entity: options.strict_entity ?? false, aliases: options.aliases ?? [] }
}

export function defaultMediaOptions(platform) {
  return platform === 'baidu' ? collectionOptions(platform) : {
    max_items: 40, max_scrolls: 2, strict_entity: false, aliases: [], sort: 0,
    publish_time: 0, duration: '', scope: '', content_type: '',
  }
}
