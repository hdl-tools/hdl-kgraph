// #419: an SDC path names an unnamed generate block by its IEEE 1800 §27.6
// name only. The constructs of top, in order: the loop genblk1, the ifs
// genblk2 and genblk03 (genblk3 is a parameter of top), the loop genblk4
// with its unnamed if genblk4[0].genblk1, the else-if chain genblk5 (one
// construct) and the case genblk6.
module cleaf(input logic ca, cb, d, s, output logic q);
  logic a_q, sel, m;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) sel <= s;
  assign m = sel ? a_q : 1'b0;
  always_ff @(posedge cb) q <= m;      // unsynchronized ca -> cb
endmodule
module top(input logic ca, cb, input logic [7:0] d, s, output logic [7:0] q);
  parameter genblk3 = 1;
  for (genvar i = 0; i < 2; i++) begin
    cleaf u (.ca(ca), .cb(cb), .d(d[i]), .s(s[i]), .q(q[i]));
  end
  if (1) begin
    cleaf u (.ca(ca), .cb(cb), .d(d[2]), .s(s[2]), .q(q[2]));
  end
  if (genblk3) begin
    cleaf u (.ca(ca), .cb(cb), .d(d[3]), .s(s[3]), .q(q[3]));
  end
  for (genvar j = 0; j < 1; j++) begin
    if (1) begin
      cleaf u (.ca(ca), .cb(cb), .d(d[4]), .s(s[4]), .q(q[4]));
    end
  end
  if (0) begin
  end else if (1) begin
    cleaf u (.ca(ca), .cb(cb), .d(d[5]), .s(s[5]), .q(q[5]));
  end
  case (1)
    1: begin
      cleaf u (.ca(ca), .cb(cb), .d(d[6]), .s(s[6]), .q(q[6]));
    end
    default: begin
    end
  endcase
endmodule
