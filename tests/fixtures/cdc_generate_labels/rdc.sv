// #393: the RDC view. Each rleaf's r_q (ca) resets q (cb) asynchronously;
// one copy in each of the if blocks g1 and g2, the second's waived.
module rleaf(input logic ca, cb, d, output logic q);
  logic r_q;
  always_ff @(posedge ca) r_q <= d;
  always_ff @(posedge cb or posedge r_q)
    if (r_q) q <= 1'b0; else q <= d;
endmodule
module top(input logic ca, cb, input logic [1:0] d, output logic [1:0] q);
  if (1) begin : g1
    rleaf u (.ca(ca), .cb(cb), .d(d[0]), .q(q[0]));
  end
  if (1) begin : g2
    rleaf u (.ca(ca), .cb(cb), .d(d[1]), .q(q[1]));
  end
endmodule
