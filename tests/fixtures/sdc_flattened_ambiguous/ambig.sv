// #372: ambiguous flattened get_cells names (2-way u_x_y_z and 4-way u_a_b_c_d).
module csync(input logic clk, input logic din, output logic q);
  always_ff @(posedge clk) q <= din;
endmodule
module dsync(input logic clk, input logic din, output logic q);
  always_ff @(posedge clk) q <= din;
endmodule
module xa(input logic clk, input logic din, output logic q);
  csync y_z(.clk(clk), .din(din), .q(q));
endmodule
module xb(input logic clk, input logic din, output logic q);
  dsync z(.clk(clk), .din(din), .q(q));
endmodule

module mb1(input logic clk, input logic din, output logic q);
  csync c_d(.clk(clk), .din(din), .q(q));
endmodule
module ma1(input logic clk, input logic din, output logic q1, output logic q2);
  mb1 b(.clk(clk), .din(din), .q(q1));
  csync b_c_d(.clk(clk), .din(din), .q(q2));
endmodule
module mab(input logic clk, input logic din, output logic q);
  dsync c_d(.clk(clk), .din(din), .q(q));
endmodule
module mabc(input logic clk, input logic din, output logic q);
  dsync d(.clk(clk), .din(din), .q(q));
endmodule

module top(
    input logic clk_a, input logic clk_b, input logic d,
    output logic qx, output logic qy,
    output logic q1, output logic q2, output logic q3, output logic q4);
  logic ax, ay, a1, a2, a3;
  always_ff @(posedge clk_a) begin
    ax <= !d; ay <= d;
    a1 <= d; a2 <= !d; a3 <= d;
  end
  xa u_x     (.clk(clk_b), .din(ax), .q(qx));          // u_x/y_z
  xb u_x_y   (.clk(clk_b), .din(ay), .q(qy));          // u_x_y/z
  ma1 u_a    (.clk(clk_b), .din(a1), .q1(q1), .q2(q2));// u_a/b/c_d, u_a/b_c_d
  mab u_a_b  (.clk(clk_b), .din(a2), .q(q3));          // u_a_b/c_d
  mabc u_a_b_c(.clk(clk_b), .din(a3), .q(q4));         // u_a_b_c/d
endmodule
