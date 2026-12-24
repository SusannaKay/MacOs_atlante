// Ponte sicuro tra la finestra e il processo principale.
const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("atlanteBridge", {
  getConfig: () => ipcRenderer.invoke("config:get"),
  setConfig: (c) => ipcRenderer.invoke("config:set", c),
  download: (url) => ipcRenderer.invoke("download", url),
  onCommand: (fn) => ipcRenderer.on("command", (_e, cmd) => fn(cmd)),
  aiStatus: () => ipcRenderer.invoke("ai:status"),
  aiModels: () => ipcRenderer.invoke("ai:models"),
  onAiStatus: (fn) => ipcRenderer.on("ai-status", (_e, st) => fn(st)),
  aiAsk: (q) => ipcRenderer.invoke("ai:ask", q),
  aiAskJobs: () => ipcRenderer.invoke("ai:ask-jobs"),
  aiAskClear: () => ipcRenderer.invoke("ai:ask-clear"),
  onAiAskJobs: (fn) => ipcRenderer.on("ai-ask-jobs", (_e, jobs) => fn(jobs)),
  vaultRequest: (p, opts) => ipcRenderer.invoke("vault:request", p, opts),
  vaultStatus: () => ipcRenderer.invoke("vault:status"),
  vaultOffline: () => ipcRenderer.invoke("vault:offline"),
  vaultSyncSoon: () => ipcRenderer.invoke("vault:sync-soon"),
  vaultSyncNow: () => ipcRenderer.invoke("vault:sync-now"),
  vaultReveal: () => ipcRenderer.invoke("vault:reveal"),
  onVaultStatus: (fn) => ipcRenderer.on("vault-status", (_e, st) => fn(st)),
  engineStatus: () => ipcRenderer.invoke("engine:status"),
  engineRetry: () => ipcRenderer.invoke("engine:retry"),
  engineDefaultVault: () => ipcRenderer.invoke("engine:default-vault"),
  pickFolder: (opts) => ipcRenderer.invoke("engine:pick-folder", opts),
  onEngineStatus: (fn) => ipcRenderer.on("engine-status", (_e, st) => fn(st)),
  platform: process.platform,
});
