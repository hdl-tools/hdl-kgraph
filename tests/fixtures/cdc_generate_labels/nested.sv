// #393: an unnamed loop and an unnamed if nested in the named block o.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;       // unsynchronized ca -> cb
endmodule
module top(input logic ca, cb, input logic [2:0] d, output logic [2:0] q);
  if (1) begin : o
    for (genvar i = 0; i < 2; i++) begin
      if (1) begin
        leaf u (.ca(ca), .cb(cb), .d(d[i]), .q(q[i]));
      end
    end
  end
  leaf v (.ca(ca), .cb(cb), .d(d[2]), .q(q[2]));
endmodule
