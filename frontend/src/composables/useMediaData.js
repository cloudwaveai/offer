import { reactive, watch } from 'vue'
import { useLatestRequest } from './useLatestRequest'
import { usePolling } from './usePolling'

export function useMediaData(platform, api, taskId = { value: null }) {
  const state = reactive({ rows: [], total: 0, page: 1, pageSize: 10, input: '', query: '', keyword: '',
    view: 'posts', recognition: 'all', loading: false, loaded: false, error: '',
    detail: null, detailOpen: false, detailLoading: false, opening: false,
    relatedDetail: null, relatedOpen: false, relatedPageSize: 10,
    hits: [], hitsTotal: 0, hitsPage: 1, hitsLoading: false, hitsLoaded: false, hitsError: '' })
  const listRequest = useLatestRequest(), detailRequest = useLatestRequest(), hitsRequest = useLatestRequest()
  function clearOccurrences() {
    state.hits=[];state.hitsTotal=0;state.hitsPage=1;state.hitsLoading=false;state.hitsLoaded=false;state.hitsError=''
    void hitsRequest(async () => null, () => {})
  }
  const isRelated = () => platform.value === 'baidu' && state.view === 'related-searches'
  const filters = () => ({ platform: platform.value, task_id: taskId.value || undefined, q: state.query,
    ...(state.keyword ? { keyword: state.keyword } : {}),
    ...(!isRelated() && state.recognition !== 'all' ? { recognition: state.recognition } : {}),
    ...(!isRelated() ? { include_duplicates: false } : {}) })
  async function load(config = {}) {
    state.loading = true
    state.error = ''
    const path = isRelated() ? 'related-searches' : 'posts'
    const params = { ...filters(), page: state.page, page_size: state.pageSize }
    try {
      await listRequest(options => api.get(`/desktop/media/${path}`, {
        ...config, ...options, params,
        signal: config.signal ? AbortSignal.any([config.signal, options.signal]) : options.signal,
      }), result => {
        if (config.signal?.aborted) return
        state.rows = result.items; state.total = result.total; state.loaded = true
        if (Number.isInteger(result.page) && result.page > 0) state.page = result.page
      }, () => { state.loading = false })
    } catch {
      if (!config.signal?.aborted) {
        state.rows = []; state.total = 0; state.loaded = false
        state.error = '读取本地舆情数据失败，请刷新重试'
      }
    }
  }
  const { refresh } = usePolling(load, 0)
  const reload = () => refresh({ cancel: true })
  function filter() { state.page = 1; state.query = state.input.trim(); return reload() }
  function changePage(page) { state.page = page; return reload() }
  function changeSize(size) { state.pageSize = size; state.page = 1; return reload() }
  function changeFilters() { state.page = 1; return reload() }
  watch(() => [platform.value, taskId.value], () => {
    state.rows = []; state.total = 0; state.page = 1; state.loaded = false
    state.input = ''; state.query = ''; state.keyword = ''; state.recognition = 'all'; state.view = 'posts'
    state.detailOpen = false; state.detail = null
    state.relatedOpen = false; state.relatedDetail = null
    clearOccurrences()
    void detailRequest(async () => null, () => {})
    void reload()
  })
  watch(() => state.view, () => { state.page = 1; state.relatedOpen = false; state.relatedDetail = null; clearOccurrences(); void reload() })
  async function showDetail(item) {
    state.relatedOpen=false;state.relatedDetail=null
    clearOccurrences()
    state.detail = null; state.detailOpen = true; state.detailLoading = true
    const key = platform.value
    try {
      await detailRequest(options => api.get(`/desktop/media/posts/${item.id}`, {
        ...options, params: taskId.value ? { task_id: taskId.value } : undefined,
      }), result => {
        if (key === platform.value) state.detail = result
      }, () => { state.detailLoading = false })
    } catch { state.detailOpen = false }
  }
  async function showRelatedDetail(item) {
    clearOccurrences();state.detailOpen=false;state.detail=null
    void detailRequest(async()=>null,()=>{})
    state.relatedDetail=item;state.relatedOpen=true
    await loadRelatedOccurrences(1)
  }
  async function loadRelatedOccurrences(page=1) {
    if(platform.value!=='baidu' || !state.relatedDetail)return
    const {keyword,term}=state.relatedDetail
    state.hitsLoading=true;state.hitsError='';state.hitsPage=page
    try {
      await hitsRequest(options=>api.get('/desktop/media/related-searches/occurrences',{...options,
        params:{keyword,term,task_id:taskId.value||undefined,page,page_size:state.relatedPageSize}}),data=>{
        if(platform.value!=='baidu' || state.relatedDetail?.keyword!==keyword || state.relatedDetail?.term!==term)return
        state.hits=data.items;state.hitsTotal=data.total;state.hitsPage=data.page;state.hitsLoaded=true
      },()=>{state.hitsLoading=false})
    } catch {state.hits=[];state.hitsError='出现记录读取失败，请重试'}
  }
  function changeRelatedSize(size) {
    if(![10,20,50].includes(size))return
    state.relatedPageSize=size
    return loadRelatedOccurrences(1)
  }
  async function loadOccurrences(page=1) {
    if(platform.value!=='baidu' || !state.detail?.dedup)return
    const id=state.detail.id
    state.hitsLoading=true;state.hitsError=''
    try {
      await hitsRequest(options=>api.get(`/desktop/media/posts/${id}/occurrences`,{...options,params:{page,page_size:10}}),data=>{
        if(state.detail?.id!==id || platform.value!=='baidu')return
        state.hits=data.items;state.hitsTotal=data.total;state.hitsPage=data.page;state.hitsLoaded=true
      },()=>{state.hitsLoading=false})
    } catch {state.hits=[];state.hitsError='命中记录读取失败，请重试'}
  }
  async function openOriginal() {
    if (!state.detail || state.opening) return
    state.opening = true
    try { await api.post(`/desktop/media/posts/${state.detail.id}/open`) }
    finally { state.opening = false }
  }
  return { state, reload, filter, changePage, changeSize, changeFilters, showDetail, loadOccurrences,
    showRelatedDetail,loadRelatedOccurrences,changeRelatedSize,openOriginal }
}
