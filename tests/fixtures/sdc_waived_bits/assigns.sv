// #722: flops of one clock behind the bits of one vector.
module top(input logic ca, cb, d, e, output logic z, y);
  logic a0, a1;
  logic [1:0] w;
  always_ff @(posedge cb) a0 <= d;
  always_ff @(posedge cb) a1 <= e;
  assign w[0] = a0;
  assign w[1] = a1;
  always_ff @(posedge ca) z <= w[1];
  always_ff @(posedge ca) y <= ^w;
endmodule
