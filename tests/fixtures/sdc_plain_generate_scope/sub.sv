// #401: plain.sv's top one level down, as m in top: m/u/... names m.u alone.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;       // unsynchronized ca -> cb
endmodule
module mid(input logic ca, cb, input logic [1:0] d, output logic [1:0] q);
  leaf u (.ca(ca), .cb(cb), .d(d[0]), .q(q[0]));
  if (1) begin : g
    leaf u (.ca(ca), .cb(cb), .d(d[1]), .q(q[1]));
  end
endmodule
module top(input logic ca, cb, input logic [1:0] d, output logic [1:0] q);
  mid m (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
