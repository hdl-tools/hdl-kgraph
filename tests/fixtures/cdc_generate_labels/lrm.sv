// #393: IEEE 1800-2017 §27.6's example, with an instance in each block:
// the implicit names genblk1, genblk02 (genblk2 is a parameter), g1's own
// genblk1, genblk4[0].genblk1, genblk5; then an else-if chain and a case.
module top;
  parameter genblk2 = 0;
  genvar i;
  if (genblk2) s a1(); else s b1();
  if (genblk2) s a2(); else s b2();
  for (i = 0; i < 1; i = i + 1) begin : g1
    if (1) s a3();
  end
  for (i = 0; i < 1; i = i + 1)
    if (1) s a4();
  if (1) s a5();
  if (0) s a6(); else if (1) s b6(); else begin s c6(); end
  generate case (1) 1: s a7(); default: begin : named s b7(); end endcase endgenerate
endmodule
module s; endmodule
