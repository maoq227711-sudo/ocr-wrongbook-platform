import { beforeEach, describe, expect, it } from "vitest";
import { useBasketStore, type BasketQuestion } from "../stores/basketStore";

const Q1: BasketQuestion = {
  id: 11,
  subject: "高等数学",
  question_type: "calculation",
  stem_text: "计算定积分",
  wrong_count: 2,
  tags: ["定积分"],
};

const Q2: BasketQuestion = {
  id: 22,
  subject: "数据结构",
  question_type: "single_choice",
  stem_text: "红黑树性质",
  wrong_count: 1,
  tags: ["红黑树"],
};

describe("useBasketStore", () => {
  beforeEach(() => {
    localStorage.clear();
    useBasketStore.getState().clear();
  });

  it("支持去重加入、上下调整顺序与移除", () => {
    const store = useBasketStore.getState();
    store.addItem(Q1);
    store.addItem(Q1); // 重复加入应忽略
    store.addMany([Q1, Q2]);

    expect(useBasketStore.getState().items.map((x) => x.id)).toEqual([11, 22]);
    expect(useBasketStore.getState().hasItem(22)).toBe(true);

    useBasketStore.getState().moveItem(1, "up");
    expect(useBasketStore.getState().items.map((x) => x.id)).toEqual([22, 11]);

    useBasketStore.getState().removeItem(22);
    expect(useBasketStore.getState().items.map((x) => x.id)).toEqual([11]);
  });
});
