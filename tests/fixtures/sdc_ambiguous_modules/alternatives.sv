// #521: the arms of one generate hold one p, of two modules.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
endmodule
module other(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
endmodule
module top #(parameter X = 0) (input logic ca, cb, d, output logic q);
  if (X) begin : g
    leaf p (.ca(ca), .cb(cb), .d(d), .q(q));
  end else begin : g
    other p (.ca(ca), .cb(cb), .d(d), .q(q));
  end
endmodule
