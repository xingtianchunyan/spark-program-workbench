// A mono 16 kHz AudioContext handles resampling before the worklet runs.
// Each transfer is 40 ms. No microphone audio is sent to the output device.
class MeetingMicrophone extends AudioWorkletProcessor {
  constructor() {
    super();
    this.frame = new Int16Array(640);
    this.used = 0;
  }
  process(inputs) {
    const samples = inputs[0]?.[0];
    if (samples) {
      for (const sample of samples) {
        this.frame[this.used++] = Math.max(-32768, Math.min(32767, Math.round(sample * 32768)));
        if (this.used === this.frame.length) {
          this.port.postMessage(this.frame, [this.frame.buffer]);
          this.frame = new Int16Array(640);
          this.used = 0;
        }
      }
    }
    return true;
  }
}
registerProcessor('spark-meeting-microphone', MeetingMicrophone);
