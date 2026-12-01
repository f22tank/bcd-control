import { describe as group, expect, it } from "vitest";
import { describe, formatDuration, formatFrequency, parseFrequency } from "./format";

group("frequencies", () => {
  it("formats Hz as MHz", () => {
    expect(formatFrequency(154_430_000)).toBe("154.4300 MHz");
    expect(formatFrequency(null)).toBe("—");
  });
  it("parses user input", () => {
    expect(parseFrequency("154.43")).toBe(154_430_000);
    expect(parseFrequency("121.9 MHz")).toBe(121_900_000);
    expect(parseFrequency("118300000")).toBe(118_300_000);
    expect(parseFrequency("abc")).toBeNull();
    expect(parseFrequency("5")).toBeNull();
  });
});

group("labels", () => {
  it("prefers channel, then talkgroup, then frequency", () => {
    expect(describe({ channel: "Fire", talkgroup: "1" })).toBe("Fire");
    expect(describe({ channel: "", talkgroup: "4417" })).toBe("TG 4417");
    // The scanner's own channel name wins; the library name fills in when it has none.
    expect(describe({ channel: "", talkgroup: "34640", tg: { alpha_tag: "RFD 2 Tac 2" } })).toBe("RFD 2 Tac 2");
    expect(describe({ channel: "Tac 2", talkgroup: "34640", tg: { alpha_tag: "RFD 2 Tac 2" } })).toBe("Tac 2");
    expect(describe({ frequency_hz: 118_300_000 })).toBe("118.3000 MHz");
  });
  it("formats durations", () => {
    expect(formatDuration(null)).toBe("live");
    expect(formatDuration(4.53)).toBe("4.5 s");
    expect(formatDuration(125)).toBe("2m 5s");
  });
});
