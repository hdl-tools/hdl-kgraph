// One non-ANSI port per way to split its declaration (#450). `n`-names are
// not ports: they stay SIGNALs.
module forms (clk, d, a, b, c, e, f, g, h, i, j, k, l, m, o, p, r, s, t, u);
  input clk;
  input d;
  wire d;
  output a;
  reg a;
  output b;
  logic b;
  output [7:0] c;
  reg [7:0] c;
  output e;
  wire e = d;
  output f;
  reg [1:0] f;
  // The redeclaration first.
  reg [3:0] g;
  output [3:0] g;
  // The range or signing on one of the two only.
  output [7:0] h;
  reg h;
  output signed [7:0] i;
  reg [7:0] i;
  output [31:0] j;
  integer j;
  // One declaration, typed in place.
  output reg [7:0] k;
  output wire [3:0] l;
  output logic m [0:3], o;
  output var logic [2:0] p;
  output [1:0] r;
  // An attribute, an unpacked dimension and an initializer of its own.
  output s;
  (* ASYNC_REG = "TRUE" *) reg s = 1'b0;
  output t;
  reg [7:0] t [0:3];
  output u;
  my_type u;
  reg n1;
  wire [7:0] n2;
  always @(posedge clk) n1 <= n2[0];
endmodule
