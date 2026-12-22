import { countWords } from "@/lib/timeline/chat/message/wordCount";

describe("countWords", () => {
  test("counts the words of a known answer", () => {
    expect(countWords("We decided to raise the price by ten percent.")).toBe(9);
  });

  test("ignores extra whitespace and line breaks", () => {
    expect(countWords("  one two\n\nthree\tfour  ")).toBe(4);
  });

  test("counts nothing in an empty answer", () => {
    expect(countWords("")).toBe(0);
    expect(countWords("  \n ")).toBe(0);
  });
});
