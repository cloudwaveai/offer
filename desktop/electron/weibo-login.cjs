'use strict';

// Fixed read of account configuration already loaded by the Weibo app. Runs in
// the page's main world because isolated DOM worlds cannot see Vue's store.
// No request, input, identity value, token or cookie leaves this function.
function readWeiboLoginState() {
  const root = document.getElementById('app');
  const store = root?.__vue__?.$store || root?.__vue_app__?.config?.globalProperties?.$store;
  const state = store?.state;
  const configs = [state?.config, state?.config?.config].filter(value => value && typeof value === 'object');
  const config = configs.find(value => typeof value.login === 'boolean');
  const evidence = { store_present: !!store, config_present: configs.length > 0,
    login_type: typeof config?.login };
  if (!config) return { ...evidence, state: 'unknown', reason: 'account_config_unavailable' };
  if (configs.some(value => typeof value.login === 'boolean' && value.login !== config.login))
    return { ...evidence, state: 'unknown', reason: 'conflicting_account_config' };
  return { ...evidence, state: config.login ? 'logged_in' : 'logged_out', reason: 'account_config' };
}

module.exports = { readWeiboLoginState };
