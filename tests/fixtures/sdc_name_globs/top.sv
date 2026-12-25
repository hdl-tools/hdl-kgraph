// SDC globs in the bits, and in or behind the `_reg`, of register names (#705). Each register
// of `m` on `ca` is read by one on `cb` that has its name and bit: `rv_2` takes `v[2]`.
module sub(input logic ca, cb, d, output logic q);
  logic s;
  always_ff @(posedge ca) s <= d;
  always_ff @(posedge cb) q <= s;
endmodule
module m(input logic ca, cb, d, input logic [15:0] i);
  logic ab, ab2;
  logic [3:0] v;
  logic [15:0] w;
  logic [1:0] k [0:2];
  logic a_q;
  logic rab, rab2, rv_0, rv_1, rv_2, rv_3, rw_0, rw_1, rw_2, rw_3, rw_4, rw_5, rw_6, rw_7, rw_8,
    rw_9, rw_10, rw_11, rw_12, rw_13, rw_14, rw_15, rk_0_0, rk_0_1, rk_1_0, rk_1_1, rk_2_0,
    rk_2_1, rg_0, rg_1, rg_2, rg_3;
  always_ff @(posedge ca) ab <= d;
  always_ff @(posedge ca) ab2 <= d;
  always_ff @(posedge ca) v <= i[3:0];
  always_ff @(posedge ca) w <= i;
  always_ff @(posedge ca) begin k[0] <= i[1:0]; k[1] <= i[3:2]; k[2] <= i[5:4]; end
  always_ff @(posedge cb) rab <= ab;
  always_ff @(posedge cb) rab2 <= ab2;
  always_ff @(posedge cb) rv_0 <= v[0];
  always_ff @(posedge cb) rv_1 <= v[1];
  always_ff @(posedge cb) rv_2 <= v[2];
  always_ff @(posedge cb) rv_3 <= v[3];
  always_ff @(posedge cb) rw_0 <= w[0];
  always_ff @(posedge cb) rw_1 <= w[1];
  always_ff @(posedge cb) rw_2 <= w[2];
  always_ff @(posedge cb) rw_3 <= w[3];
  always_ff @(posedge cb) rw_4 <= w[4];
  always_ff @(posedge cb) rw_5 <= w[5];
  always_ff @(posedge cb) rw_6 <= w[6];
  always_ff @(posedge cb) rw_7 <= w[7];
  always_ff @(posedge cb) rw_8 <= w[8];
  always_ff @(posedge cb) rw_9 <= w[9];
  always_ff @(posedge cb) rw_10 <= w[10];
  always_ff @(posedge cb) rw_11 <= w[11];
  always_ff @(posedge cb) rw_12 <= w[12];
  always_ff @(posedge cb) rw_13 <= w[13];
  always_ff @(posedge cb) rw_14 <= w[14];
  always_ff @(posedge cb) rw_15 <= w[15];
  always_ff @(posedge cb) rk_0_0 <= k[0][0];
  always_ff @(posedge cb) rk_0_1 <= k[0][1];
  always_ff @(posedge cb) rk_1_0 <= k[1][0];
  always_ff @(posedge cb) rk_1_1 <= k[1][1];
  always_ff @(posedge cb) rk_2_0 <= k[2][0];
  always_ff @(posedge cb) rk_2_1 <= k[2][1];
  sub a_i (.ca, .cb, .d, .q(a_q));
  if (1) begin : gg
    logic [3:0] v;
    always_ff @(posedge ca) v <= i[7:4];
    always_ff @(posedge cb) rg_0 <= v[0];
    always_ff @(posedge cb) rg_1 <= v[1];
    always_ff @(posedge cb) rg_2 <= v[2];
    always_ff @(posedge cb) rg_3 <= v[3];
  end
endmodule
module n(input logic ca, cb, d);
  logic ab, rt;
  always_ff @(posedge ca) ab <= d;
  always_ff @(posedge cb) rt <= ab;
endmodule
module top(input logic ca, cb, d, input logic [15:0] i);
  m u (.ca, .cb, .d, .i);
  n t (.ca, .cb, .d);
endmodule
