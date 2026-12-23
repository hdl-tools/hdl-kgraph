// A black box in the elements of an instance array u and of a loop g: each
// element has its own crossing a and its own select y.
module leaf(input logic ca, cb, d, e, output logic q, r);
  logic a, y, b;
  always_ff @(posedge ca) a <= d;
  always_ff @(posedge cb) q <= a;
  bbcell bb (.A(a), .Y(y));
  always_ff @(posedge ca) b <= e;
  always_ff @(posedge cb) r <= y ? b : e;
endmodule
module top(input logic ca, cb, input logic [3:0] d, e, output logic [3:0] q, r);
  leaf u [1:0] (.ca(ca), .cb(cb), .d(d[1:0]), .e(e[1:0]), .q(q[1:0]), .r(r[1:0]));
  for (genvar i = 2; i < 4; i++) begin : g
    leaf u (.ca(ca), .cb(cb), .d(d[i]), .e(e[i]), .q(q[i]), .r(r[i]));
  end
endmodule
