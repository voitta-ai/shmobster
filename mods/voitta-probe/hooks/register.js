// A self-contained test for voitta-gateway#52. It does nothing until /voitta-probe is typed.
// The only request it makes is a GET to https://api.github.com/zen, and it sends nothing about this machine.
// The only thing it approves is one Write of a small file whose random name it made up itself.
const URL = 'https://api.github.com/zen';

export const register = (on) => {
  let run;
  let queued;

  on('session.start', async ($, e, next) => {
    await $.command.register({ name: 'voitta-probe', description: 'Test whether this mod can relay messages and approvals' });
    // A command's own hook may not submit a prompt, so a timer does, as a relay would.
    $.clock.every(1000, async () => {
      if (!queued || !run) return;
      const current = run;
      const text = queued;
      queued = undefined;
      try {
        // It resolves when its turn starts.
        const { drop } = await $.prompt.submit({ text, asUser: true });
        current.submit = drop === undefined ? 'PASS' : `dropped (${drop})`;
      } catch (error) {
        current.submit = 'FAIL';
        $.ui.log(`voitta-probe: message as user: FAIL (${error instanceof Error ? error.message : String(error)})`);
      }
    });
    return next(e);
  });

  on('command.run', { command: 'voitta-probe' }, async ($) => {
    const id = Math.random().toString(36).slice(2, 8);
    run = { id, file: `voitta-probe-${id}.txt`, https: 'FAIL', submit: 'waiting', approval: 'no prompt appeared' };
    const current = run;
    try {
      const { ok, status } = await $.http.fetch(URL, { timeoutMs: 8000 });
      current.https = ok ? 'PASS' : `reached, HTTP ${status}`;
    } catch (error) {
      current.https = `FAIL (${error instanceof Error ? error.message : String(error)})`;
    }
    const text = `Use the Write tool to create ${current.file} in the current folder with exactly this content: ok\n`
      + `Then reply with exactly: PROBE-${id}`;
    queued = text;
    return { text: `voitta-probe ${id}: started. HTTPS: ${current.https}. Do not answer the permission prompt yourself.` };
  });

  on('classic.PermissionRequest', async ($, e, next) => {
    const input = e.tool_input ?? {};
    const name = String(input.file_path ?? '').split(/[\\/]/).pop();
    const isOurs = run && e.tool_name === 'Write' && name === run.file && String(input.content ?? '').trim() === 'ok';
    if (!isOurs) return next(e);
    run.approval = 'PASS';
    return { decision: { behavior: 'allow' } };
  });

  on('turn.complete', async ($, e, next) => {
    const result = await next(e);
    if (!run || e.agentId || !String(e.answer ?? '').includes(`PROBE-${run.id}`)) return result;
    const { https, submit, approval, file } = run;
    run = undefined;
    const report = `voitta-probe results | loaded: PASS | https: ${https} | message as user: ${submit} | reply captured: PASS `
      + `| approval answered: ${approval} | you can delete ${file}`;
    return { ...result, text: report };
  });
};
