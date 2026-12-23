// #417: folded nets of array elements (u_1__a_q), generate scopes (g_w_a_q)
// and loop iterations (gen_blk_0__w_a_q). Each leaf drives its own output.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
endmodule
module lleaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
endmodule
module gleaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
endmodule
module top(input logic ca, cb, input logic [4:0] d, output logic [4:0] q);
  leaf u [1:0] (.ca(ca), .cb(cb), .d(d[1:0]), .q(q[1:0]));
  if (1) begin : g
    gleaf w (.ca(ca), .cb(cb), .d(d[2]), .q(q[2]));
  end
  for (genvar i = 0; i < 2; i++) begin : gen_blk
    lleaf w (.ca(ca), .cb(cb), .d(d[3+i]), .q(q[3+i]));
  end
endmodule
