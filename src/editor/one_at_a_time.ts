/** `work` run one at a time: a call while it runs means one more run once it ends (reading the newest state then) */
export function oneAtATime(work: () => Promise<unknown>): () => void {
  let running = false;
  let again = false;
  const run = () => {
    if (running) {
      again = true;
      return;
    }
    running = true;
    again = false;
    work().catch(() => {}).finally(() => {
      running = false;
      if (again) run();
    });
  };
  return run;
}
