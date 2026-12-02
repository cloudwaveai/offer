'use strict';
class ErrorDialogs {
  constructor(show, canShow = () => true) {
    this.showDialog = show; this.canShow = canShow; this.pending = new Map(); this.queue = Promise.resolve();
  }
  show(value) {
    const message = String(value || '操作失败').slice(0, 500);
    if (this.pending.has(message)) return this.pending.get(message);
    const result = this.queue.then(() => { if (this.canShow()) return this.showDialog(message); })
      .catch(() => console.warn('Operation error dialog could not be displayed'))
      .finally(() => this.pending.delete(message));
    this.pending.set(message, result); this.queue = result;
    return result;
  }
}
module.exports = { ErrorDialogs };
