package lists

import (
	"errors"
	"strings"
	"testing"
)

func TestCheckQuota(t *testing.T) {
	t.Parallel()
	set := func(n int, prefix string) map[string]bool {
		m := map[string]bool{}
		for i := range n {
			m[prefix+string(rune('a'+i))] = true
		}
		return m
	}
	cases := []struct {
		name                  string
		others, before, after map[string]bool
		wantErr               bool
	}{
		{"剛好 25 種", set(20, "x"), nil, set(5, "y"), false},
		{"第 26 種", set(20, "x"), nil, set(6, "y"), true},
		{"同名不耗額度", set(25, "x"), nil, set(25, "x"), false},
		{"原本就超過、刪東西不擋", set(25, "x"), set(5, "y"), set(3, "y"), false},
		{"原本就超過、再加一種要擋", set(25, "x"), set(3, "y"), set(4, "y"), true},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			t.Parallel()
			if err := CheckQuota(c.others, c.before, c.after); (err != nil) != c.wantErr {
				t.Fatalf("err = %v, wantErr %v", err, c.wantErr)
			}
		})
	}
}

func TestComputeProgress(t *testing.T) {
	t.Parallel()
	items := []CatalogItem{
		{ID: 1, Bag: BagDomestic}, {ID: 2, Bag: BagDomestic},
		{ID: 3, Bag: BagDomestic, PackID: 7}, // 專區物品
		{ID: 4, Bag: BagCarryOn}, {ID: 5, Bag: BagChecked},
	}
	dom := List{ID: "list-0001", Type: TypeDomestic, Packs: []int64{7},
		Checks: map[string]bool{"i:1": true, "i:2": true, "i:3": true}}

	if p := ComputeProgress(dom, items, map[int64]bool{7: true}); !p.Complete || p.Bags[0].Total != 3 {
		t.Fatalf("專區可用時應該 3/3 完成：%+v", p)
	}
	// 專區不能用了（例如退款）：不算進分母，剩下的也全勾了
	if p := ComputeProgress(dom, items, map[int64]bool{}); !p.Complete || p.Bags[0].Total != 2 {
		t.Fatalf("專區不能用時應該 2/2：%+v", p)
	}

	intl := List{ID: "list-0002", Type: TypeInternational, Checks: map[string]bool{"i:4": true},
		Custom: []Custom{{ID: "cust-0001", Name: "相機", Bag: BagChecked, CategoryID: 1}}}
	p := ComputeProgress(intl, items, nil)
	if p.Bags[0].Bag != BagCarryOn || p.Bags[0].Percent != 100 || p.Bags[1].Total != 2 || p.Complete {
		t.Fatalf("國外要兩個行李位置都完成才算完成：%+v", p)
	}
}

func TestCleanName(t *testing.T) {
	t.Parallel()
	const bad = "名稱含有不允許的字元"
	cases := []struct {
		name, in, want, wantErr string
	}{
		{"一般名稱", "  相機  ", "相機", ""},
		{"空白", "   ", "", "名稱不能空白"},
		{"NUL", "相\x00機", "", bad},
		{"中間的換行", "相\n機", "", bad},
		{"中間的 Tab", "相\t機", "", bad},
		{"U+001F", "相\x1f機", "", bad},
		{"DEL", "相\x7f機", "", bad},
		{"C1 U+0080", "相\u0080機", "", bad},
		{"C1 U+009F", "相\u009f機", "", bad},
		{"LRE U+202A", "相\u202a機", "", bad},
		{"RLO U+202E", "相\u202e機", "", bad},
		{"LRI U+2066", "相\u2066機", "", bad},
		{"PDI U+2069", "相\u2069機", "", bad},
		{"範圍外 U+00A0 可以", "相\u00a0機", "相\u00a0機", ""},
		{"範圍外 U+2065 可以", "相\u2065機", "相\u2065機", ""},
		{"範圍外 U+202F 可以", "相\u202f機", "相\u202f機", ""},
		{"控制字元先於字數檢查", strings.Repeat("長", 41) + "\x00", "", bad},
		{"超過 40 字", strings.Repeat("長", 41), "", "名稱最多 40 個字"},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			t.Parallel()
			got, err := cleanName(c.in)
			if c.wantErr != "" {
				var ue UserError
				if !errors.As(err, &ue) || string(ue) != c.wantErr {
					t.Fatalf("err = %v, want %q", err, c.wantErr)
				}
				return
			}
			if err != nil || got != c.want {
				t.Fatalf("got %q, %v; want %q", got, err, c.want)
			}
		})
	}
}
