// #394: shadow.sv's top one level down, as m in top.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;       // unsynchronized ca -> cb
endmodule
module mid(input logic ca, cb, input logic [3:0] d, output logic [3:0] q);
  leaf u [2:0] (.ca(ca), .cb(cb), .d(d[2:0]), .q(q[2:0]));
  if (1) begin : g
    leaf u (.ca(ca), .cb(cb), .d(d[3]), .q(q[3]));
  end
endmodule
module top(input logic ca, cb, input logic [3:0] d, output logic [3:0] q);
  mid m (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
