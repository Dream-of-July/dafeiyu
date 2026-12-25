// Runs beside the page while she listens: passes on what the microphone hears, a little at a time.
globalThis.registerProcessor?.('mic', class extends AudioWorkletProcessor {
  constructor() { super(); this.part = new Float32Array(4096); this.full = 0; }
  process([[heard]]) {
    for (const x of heard || []) {
      this.part[this.full++] = x;
      if (this.full === this.part.length) { this.port.postMessage(this.part.slice()); this.full = 0; }
    }
    return true;
  }
});
