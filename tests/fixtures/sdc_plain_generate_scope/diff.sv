// #401: plain.sv with g.u on other clocks (cc -> cd), so leaf is expanded
// per instance for its domains and the rows tell the copies apart.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;       // unsynchronized ca -> cb
endmodule
module top(input logic ca, cb, cc, cd, input logic [1:0] d, output logic [1:0] q);
  leaf u (.ca(ca), .cb(cb), .d(d[0]), .q(q[0]));
  if (1) begin : g
    leaf u (.ca(cc), .cb(cd), .d(d[1]), .q(q[1]));
  end
endmodule
