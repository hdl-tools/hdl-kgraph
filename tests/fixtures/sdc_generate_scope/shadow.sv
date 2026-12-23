// #394: an instance u inside the named generate block g, next to an
// instance array u in the same parent (legal: g.u lives in scope g). The
// copies share their clocks, so only an SDC object expands leaf per
// instance; g.u / g/u / g_u name the generate copy alone.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;       // unsynchronized ca -> cb
endmodule
module top(input logic ca, cb, input logic [3:0] d, output logic [3:0] q);
  leaf u [2:0] (.ca(ca), .cb(cb), .d(d[2:0]), .q(q[2:0]));
  if (1) begin : g
    leaf u (.ca(ca), .cb(cb), .d(d[3]), .q(q[3]));
  end
endmodule
