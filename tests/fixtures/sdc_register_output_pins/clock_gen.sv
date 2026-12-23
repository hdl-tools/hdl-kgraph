// #403: clock.sv's leaf as top.u and as g.u in a generate block (#394,
// #401), g.u on other clocks.
module dleaf(input logic ca, cb, d, output logic q);
  logic div, a_q, s1;
  always_ff @(posedge ca) div <= ~div;
  always_ff @(posedge div) a_q <= d;
  always_ff @(posedge cb) begin s1 <= a_q; q <= s1; end
endmodule
module top(input logic ca, cb, cc, cd, input logic [1:0] d, output logic [1:0] q);
  dleaf u (.ca(ca), .cb(cb), .d(d[0]), .q(q[0]));
  if (1) begin : g
    dleaf u (.ca(cc), .cb(cd), .d(d[1]), .q(q[1]));
  end
endmodule
