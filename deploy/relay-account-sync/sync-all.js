'use strict';

// Executed inside the AiToEarn server container, against its installed modules.
// Reconciles official relay accounts into this self-hosted instance.
// Only accounts created at/after SYNC_SINCE are considered, so old accounts are
// never imported by accident. Existing mappings and UID conflicts are skipped.

function selectMissing(official, local, platform, since) {
  if (!Array.isArray(official) || !Array.isArray(local)) throw new Error('账号列表格式无效');
  const sinceMs = since ? Date.parse(since) : null;
  if (since && !Number.isFinite(sinceMs)) throw new Error('SYNC_SINCE 不是有效时间');

  const localRefs = new Set(local.map(x => x.relayAccountRef).filter(Boolean));
  const localUids = new Set(
    local.filter(x => x.type === platform && x.uid).map(x => x.uid),
  );
  const seen = new Set();
  const candidates = [];
  const skipped = [];

  for (const account of official) {
    if (account.type !== platform) continue;
    if (account.status !== 1) {
      skipped.push({ account: account.account, reason: 'status_unavailable' });
      continue;
    }
    if (!account.id || !account.uid || !account.nickname) {
      skipped.push({ account: account.account, reason: 'missing_fields' });
      continue;
    }
    if (localRefs.has(account.id)) continue;
    if (sinceMs !== null) {
      const createdAt = account.createdAt ? Date.parse(account.createdAt) : NaN;
      if (!Number.isFinite(createdAt) || createdAt < sinceMs) continue;
    }
    if (localUids.has(account.uid)) {
      skipped.push({ account: account.account, reason: 'uid_conflict' });
      continue;
    }
    if (seen.has(account.id)) {
      skipped.push({ account: account.account, reason: 'duplicate_official_id' });
      continue;
    }
    seen.add(account.id);
    candidates.push(account);
  }

  return { candidates, skipped };
}

async function run() {
  const mode = process.argv[2] || '--check';
  if (!['--check', '--apply'].includes(mode)) throw new Error('用法：sync-all.js --check|--apply');
  if (!process.env.SYNC_LOCAL_USER_ID) throw new Error('缺少 SYNC_LOCAL_USER_ID');

  // AiToEarn's config loader parses the process arguments at module load time.
  process.argv = [process.execPath, '/app/sync-all', '-c', '/app/config.yaml'];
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

    const platform = process.env.SYNC_PLATFORM || 'tiktok';
    const since = process.env.SYNC_SINCE || '';
    const remote = await relay.get('/v2/channels/accounts');
    const local = await service.list(process.env.SYNC_LOCAL_USER_ID, {});
    const { candidates, skipped } = selectMissing(remote?.list, local?.list, platform, since);

    if (mode === '--check') {
      console.log(JSON.stringify({
        result: 'check',
        platform,
        since: since || null,
        candidates: candidates.map(x => ({account: x.account, id: x.id})),
        skipped,
      }));
      return;
    }

    const mapped = [];
    const failed = [];
    for (const target of candidates) {
      try {
        await service.createRelayAccount(process.env.SYNC_LOCAL_USER_ID, {
          type: target.type,
          uid: target.uid,
          nickname: target.nickname,
          avatar: target.avatar,
          relayAccountRef: target.id,
        });
        mapped.push({account: target.account, id: target.id});
      } catch (error) {
        failed.push({account: target.account, id: target.id, error: String(error?.message || error)});
      }
    }

    const after = await service.list(process.env.SYNC_LOCAL_USER_ID, {});
    const afterRefs = new Set(after?.list?.map(x => x.relayAccountRef).filter(Boolean));
    const unverified = mapped.filter(x => !afterRefs.has(x.id));
    console.log(JSON.stringify({
      result: failed.length || unverified.length ? 'partial' : 'applied',
      platform,
      since: since || null,
      mapped,
      failed,
      unverified,
      skipped,
    }));
    if (failed.length || unverified.length) process.exitCode = 1;
  } finally { /* The short-lived maintenance process exits without invoking app shutdown hooks. */ }
}

if (require.main === module || process.argv[1] === '-') {
  run().then(() => process.exit(process.exitCode || 0)).catch(e => {
    console.error(`同步失败：${e.message}`);
    process.exit(1);
  });
}
module.exports = {selectMissing};
