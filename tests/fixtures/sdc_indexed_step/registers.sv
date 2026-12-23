// #474: the register s beside the instance s_reg0.
module sub(input logic ca, cb, d);
  logic x, y;
  always_ff @(posedge ca) x <= d;
  always_ff @(posedge cb) y <= x;
endmodule
module top(input logic ca, cb, input logic [1:0] d);
  logic [1:0] a, s;
  always_ff @(posedge ca) a <= d;
  always_ff @(posedge cb) s <= a;
  sub s_reg0 (.ca(ca), .cb(cb), .d(d[0]));
endmodule
