'use strict';

// Executed inside the AiToEarn server container, against its installed modules.
function selectAccount(official, local, platform, username) {
  if (!Array.isArray(official) || !Array.isArray(local)) throw new Error('账号列表格式无效');
  const matches = official.filter(x => x.type === platform && typeof x.account === 'string' && x.account.toLowerCase() === username.toLowerCase());
  if (matches.length !== 1) throw new Error(`官网账号匹配数量为 ${matches.length}，停止同步`);
  const target = matches[0];
  if (!target.id || !target.uid || !target.nickname) throw new Error('官网账号缺少 ID、UID 或昵称');
  if (target.status !== 1) throw new Error('官网账号状态不可用，停止同步');
  const existing = local.filter(x => x.relayAccountRef === target.id);
  if (existing.length > 1) throw new Error('本地存在重复 Relay 映射');
  if (existing.length === 1) return {target, existing: existing[0]};
  if (local.some(x => x.type === target.type && x.uid === target.uid)) throw new Error('本地已有相同平台 UID 但 Relay 映射不同，停止同步');
  return {target, existing: null};
}

async function run() {
  const [platform, username, mode] = process.argv.slice(2);
  if (!platform || !username || !['--check', '--apply'].includes(mode) || !process.env.SYNC_LOCAL_USER_ID) throw new Error('用法：sync.js <platform> <username> --check|--apply');
  // AiToEarn's config loader parses the process arguments at module load time.
  process.argv = [process.execPath, '/app/sync', '-c', '/app/config.yaml'];
  // This maintenance context must never consume jobs or schedule application tasks.
  require('@nestjs/bullmq/dist/bull.explorer').BullExplorer.prototype.register = function () {};
  require('@nestjs/schedule/dist/schedule.explorer').ScheduleExplorer.prototype.onModuleInit = function () {};
  const root = '/app/apps/aitoearn-server/src';
  const { NestFactory } = require('@nestjs/core');
  const { AppModule } = require(`${root}/app.module`);
  const { AccountService } = require(`${root}/core/channels/accounts/account.service`);
  const { RelayClientService } = require(`${root}/core/channels/relay/relay-client.service`);
  const app = await NestFactory.createApplicationContext(AppModule, {logger: false});
  try {
    const service = app.get(AccountService);
    const relay = app.get(RelayClientService);
    if (!relay.enabled) throw new Error('Relay 未启用');
    const remote = await relay.get('/v2/channels/accounts');
    const local = await service.list(process.env.SYNC_LOCAL_USER_ID, {});
    const {target, existing} = selectAccount(remote?.list, local?.list, platform, username);
    if (existing) { console.log(JSON.stringify({result:'already_mapped', platform, account:target.account})); return; }
    if (mode === '--check') { console.log(JSON.stringify({result:'ready', platform, account:target.account})); return; }
    await service.createRelayAccount(process.env.SYNC_LOCAL_USER_ID, {type:target.type, uid:target.uid, nickname:target.nickname, avatar:target.avatar, relayAccountRef:target.id});
    const after = await service.list(process.env.SYNC_LOCAL_USER_ID, {});
    const {existing: verified} = selectAccount(remote.list, after.list, platform, username);
    if (!verified) throw new Error('写入后未找到账号映射，请检查，不要自动重试');
    console.log(JSON.stringify({result:'mapped', platform, account:target.account}));
  } finally { /* The short-lived maintenance process exits without invoking app shutdown hooks. */ }
}

if (require.main === module || process.argv[1] === '-') run().then(() => process.exit(0)).catch(e => { console.error(`同步失败：${e.message}`); process.exit(1); });
module.exports = {selectAccount};
