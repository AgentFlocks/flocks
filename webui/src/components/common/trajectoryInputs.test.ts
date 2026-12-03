import { expect, it } from "vitest";
import { requestSnapshot, requestSections, sequenceChange } from "./trajectoryInputs";
it("separates prompt state, ordered context, declarations and options", () => {
  const value = { version: 1, payload: { messages: [{role:"system",content:"rules"},{role:"developer",content:"policy"},{role:"user",content:"question"},{role:"tool",content:"result"}], tools:[{name:"bash"}], options:{temperature:0.2} } };
  const sections = requestSections(requestSnapshot(value)!);
  expect(sections.prompts).toHaveLength(2);
  expect(sections.context.map(m => m.role)).toEqual(["user","tool"]);
  expect(sections.tools).toEqual([{name:"bash"}]);
  expect(requestSnapshot(undefined)).toBeNull();
});
it("preserves ordered additions, replacements and removals without inventing changes", () => {
  expect(sequenceChange(["a","b","c"],["a","new","c"])).toEqual({unchanged:2,before:["b"],after:["new"]});
  expect(sequenceChange(["a"],["a","b"])).toEqual({unchanged:1,before:[],after:["b"]});
  expect(sequenceChange(["a","b"],["b"])).toEqual({unchanged:1,before:["a"],after:[]});
});
