// #415: u_x_s_reg is the flattened name of the instance u_x/s_reg and of the
// register u/x_s_reg; h.x_s_reg is in a generate block.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
endmodule
module holds_inst(input logic ca, cb, d, output logic q);
  leaf s_reg (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
module holds_flop(input logic ca, cb, d, output logic q);
  logic a, x_s;
  always_ff @(posedge ca) a <= d;
  always_ff @(posedge cb) x_s <= a;
  assign q = x_s;
endmodule
module top(input logic ca, cb, input logic [3:0] d, output logic [3:0] q);
  holds_inst u_x (.ca(ca), .cb(cb), .d(d[0]), .q(q[0]));
  holds_flop u (.ca(ca), .cb(cb), .d(d[1]), .q(q[1]));
  holds_inst x (.ca(ca), .cb(cb), .d(d[2]), .q(q[2]));
  if (1) begin : h
    leaf x_s_reg (.ca(ca), .cb(cb), .d(d[3]), .q(q[3]));
  end
endmodule
