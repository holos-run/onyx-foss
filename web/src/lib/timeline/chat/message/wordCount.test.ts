import { countWords } from "@/lib/timeline/chat/message/wordCount";

test("counts the words of a known answer", () => {
  expect(countWords("We decided to keep the\n  pricing as it is.\n")).toBe(9);
});

test("counts no words in empty text", () => {
  expect(countWords("")).toBe(0);
  expect(countWords("  \n ")).toBe(0);
});
