// #239: more shapes. In each module x (or y) is read in clk_b; the comment
// says which launch it carries.

// not/buf drive every terminal but the last; a tri-state buffer reads its
// enable. x1/x2 carry a (clk_a); y carries en_a (clk_a) through bufif1.
module gt_multi(input logic clk_a, clk_b, d, e, output logic q1, q2, q3);
  logic a, en_a, b, x1, x2, y;
  always_ff @(posedge clk_a) a <= d;
  always_ff @(posedge clk_a) en_a <= e;
  always_ff @(posedge clk_b) b <= d;
  not n1(x1, x2, a);
  bufif1 t1(y, b, en_a);
  always_ff @(posedge clk_b) q1 <= x1;
  always_ff @(posedge clk_b) q2 <= x2;
  always_ff @(posedge clk_b) q3 <= y;
endmodule

// A Verilog-style task with an inout and named arguments, a task that writes
// a module signal itself, and a function read in a condition, through a
// nested call. x carries a, w carries a, y carries c.
module gt_calls(input logic clk_a, clk_b, input logic [7:0] d, output logic [7:0] q, r, s);
  logic [7:0] a, c, x, w, y, t;
  always_ff @(posedge clk_a) a <= d;
  always_ff @(posedge clk_a) c <= d + 8'd1;
  task tk2;
    input [7:0] v;
    inout [7:0] io;
    output [7:0] o;
    begin
      o = v ^ io;
    end
  endtask
  task automatic set_w(input logic [7:0] v);
    w = v;
  endtask
  function automatic logic inner();
    return c[0];
  endfunction
  function automatic logic outer();
    return inner();
  endfunction
  always_comb begin
    t = 8'h0;
    tk2(.v(a), .io(t), .o(x));
    set_w(a);
    if (outer()) y = 8'hff; else y = 8'h00;
  end
  always_ff @(posedge clk_b) q <= x;
  always_ff @(posedge clk_b) r <= w;
  always_ff @(posedge clk_b) s <= y;
endmodule
