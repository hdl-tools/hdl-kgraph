// #441: `always_ff` is missing on line 16. After the two headers, the parser
// reads on and finds `w`; in the selected branches it ends `other` at line 15
// and loses `w`, though it reports fewer errors.
`ifdef NARROW
module top(input logic ca, cb, output logic q);
  logic d;
  assign d = 1'b0;
`else
module top(input logic ca, cb, d, output logic q);
`endif
  leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule

module other(input logic ca, cb, d, output logic q);
  leaf v (.ca(ca), .cb(cb), .d(d), .q(q));
  @(posedge ca) begin
    if (d) q <= 1;
  end
  leaf w (.ca(ca), .cb(cb), .d(d), .q(q);
endmodule
