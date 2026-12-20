// #261: blocking assignments in a clocked process are not synchronizer stages.
// `a` crosses clk_a -> clk_b into one process; a read of a net after a blocking
// assignment to it in that process sees the new value, not a register.
// <row>_logic: logic on m2;  <row>_next: m2 copied into a further flop.

// nonblocking: two flops; logic on m2.
module bd_nb_logic(input logic clk_a, clk_b, d, en, output logic q);
  logic a, m1, m2;
  always_ff @(posedge clk_a) a <= d;
  always @(posedge clk_b) begin m1 <= a; m2 <= m1; end
  always @(posedge clk_b) if (m2) q <= 1; else q <= 0;
endmodule

// nonblocking: two flops; m2 copied into a further flop.
module bd_nb_next(input logic clk_a, clk_b, d, en, output logic q);
  logic a, m1, m2;
  always_ff @(posedge clk_a) a <= d;
  always @(posedge clk_b) begin m1 <= a; m2 <= m1; end
  always_ff @(posedge clk_b) q <= m2;
endmodule

// blocking, m2 reads m1 before it is set: two flops; logic on m2.
module bd_rev_logic(input logic clk_a, clk_b, d, en, output logic q);
  logic a, m1, m2;
  always_ff @(posedge clk_a) a <= d;
  always @(posedge clk_b) begin m2 = m1; m1 = a; end
  always @(posedge clk_b) if (m2) q <= 1; else q <= 0;
endmodule

// blocking, m2 reads m1 before it is set: two flops; m2 copied into a further flop.
module bd_rev_next(input logic clk_a, clk_b, d, en, output logic q);
  logic a, m1, m2;
  always_ff @(posedge clk_a) a <= d;
  always @(posedge clk_b) begin m2 = m1; m1 = a; end
  always_ff @(posedge clk_b) q <= m2;
endmodule

// blocking, m2 reads the new m1: one flop; logic on m2.
module bd_bb_logic(input logic clk_a, clk_b, d, en, output logic q);
  logic a, m1, m2;
  always_ff @(posedge clk_a) a <= d;
  always @(posedge clk_b) begin m1 = a; m2 = m1; end
  always @(posedge clk_b) if (m2) q <= 1; else q <= 0;
endmodule

// blocking, m2 reads the new m1: one flop; m2 copied into a further flop.
module bd_bb_next(input logic clk_a, clk_b, d, en, output logic q);
  logic a, m1, m2;
  always_ff @(posedge clk_a) a <= d;
  always @(posedge clk_b) begin m1 = a; m2 = m1; end
  always_ff @(posedge clk_b) q <= m2;
endmodule

// blocking then nonblocking: one flop; logic on m2.
module bd_bn_logic(input logic clk_a, clk_b, d, en, output logic q);
  logic a, m1, m2;
  always_ff @(posedge clk_a) a <= d;
  always @(posedge clk_b) begin m1 = a; m2 <= m1; end
  always @(posedge clk_b) if (m2) q <= 1; else q <= 0;
endmodule

// blocking then nonblocking: one flop; m2 copied into a further flop.
module bd_bn_next(input logic clk_a, clk_b, d, en, output logic q);
  logic a, m1, m2;
  always_ff @(posedge clk_a) a <= d;
  always @(posedge clk_b) begin m1 = a; m2 <= m1; end
  always_ff @(posedge clk_b) q <= m2;
endmodule

// m1 set in one branch only: the stage is not counted; logic on m2.
module bd_br_logic(input logic clk_a, clk_b, d, en, output logic q);
  logic a, m1, m2;
  always_ff @(posedge clk_a) a <= d;
  always @(posedge clk_b) begin if (en) m1 = a; m2 <= m1; end
  always @(posedge clk_b) if (m2) q <= 1; else q <= 0;
endmodule

// m1 set in one branch only: the stage is not counted; m2 copied into a further flop.
module bd_br_next(input logic clk_a, clk_b, d, en, output logic q);
  logic a, m1, m2;
  always_ff @(posedge clk_a) a <= d;
  always @(posedge clk_b) begin if (en) m1 = a; m2 <= m1; end
  always_ff @(posedge clk_b) q <= m2;
endmodule

// m1 set in every branch: one flop; logic on m2.
module bd_be_logic(input logic clk_a, clk_b, d, en, output logic q);
  logic a, m1, m2;
  always_ff @(posedge clk_a) a <= d;
  always @(posedge clk_b) begin if (en) m1 = a; else m1 = a; m2 <= m1; end
  always @(posedge clk_b) if (m2) q <= 1; else q <= 0;
endmodule

// m1 set in every branch: one flop; m2 copied into a further flop.
module bd_be_next(input logic clk_a, clk_b, d, en, output logic q);
  logic a, m1, m2;
  always_ff @(posedge clk_a) a <= d;
  always @(posedge clk_b) begin if (en) m1 = a; else m1 = a; m2 <= m1; end
  always_ff @(posedge clk_b) q <= m2;
endmodule

// a case with no default: the stage is not counted; logic on m2.
module bd_bc_logic(input logic clk_a, clk_b, d, en, output logic q);
  logic a, m1, m2;
  always_ff @(posedge clk_a) a <= d;
  always @(posedge clk_b) begin case (en) 1'b1: m1 = a; endcase m2 <= m1; end
  always @(posedge clk_b) if (m2) q <= 1; else q <= 0;
endmodule

// a case with no default: the stage is not counted; m2 copied into a further flop.
module bd_bc_next(input logic clk_a, clk_b, d, en, output logic q);
  logic a, m1, m2;
  always_ff @(posedge clk_a) a <= d;
  always @(posedge clk_b) begin case (en) 1'b1: m1 = a; endcase m2 <= m1; end
  always_ff @(posedge clk_b) q <= m2;
endmodule

// a loop: the second pass reads the new m1; logic on m2.
module bd_bl_logic(input logic clk_a, clk_b, d, en, output logic q);
  logic a, m1, m2;
  always_ff @(posedge clk_a) a <= d;
  always @(posedge clk_b) begin for (int i = 0; i < 2; i++) begin m2 <= m1; m1 = a; end end
  always @(posedge clk_b) if (m2) q <= 1; else q <= 0;
endmodule

// a loop: the second pass reads the new m1; m2 copied into a further flop.
module bd_bl_next(input logic clk_a, clk_b, d, en, output logic q);
  logic a, m1, m2;
  always_ff @(posedge clk_a) a <= d;
  always @(posedge clk_b) begin for (int i = 0; i < 2; i++) begin m2 <= m1; m1 = a; end end
  always_ff @(posedge clk_b) q <= m2;
endmodule

// As bd_bb_next, but m1 is an output port: its register may be read outside
// the design, so it stays a branch of the chain (one flop: unsynchronized).
module bd_bb_port(input logic clk_a, clk_b, d, output logic q, m1);
  logic a, m2;
  always_ff @(posedge clk_a) a <= d;
  always @(posedge clk_b) begin m1 = a; m2 = m1; end
  always_ff @(posedge clk_b) q <= m2;
endmodule
