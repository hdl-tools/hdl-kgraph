// #393: unnamed generate blocks read by their IEEE 1800 §27.6 names: the
// loop genblk1, the if genblk2, the case genblk3 (its named item c1).
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;       // unsynchronized ca -> cb
endmodule
module top(input logic ca, cb, input logic [4:0] d, output logic [4:0] q);
  for (genvar i = 0; i < 2; i++) begin
    leaf u (.ca(ca), .cb(cb), .d(d[i]), .q(q[i]));
  end
  if (1) begin
    leaf u (.ca(ca), .cb(cb), .d(d[2]), .q(q[2]));
  end
  case (1)
    1: begin : c1
      leaf u (.ca(ca), .cb(cb), .d(d[3]), .q(q[3]));
    end
    default: begin
      leaf u (.ca(ca), .cb(cb), .d(d[4]), .q(q[4]));
    end
  endcase
endmodule
