library ieee; use ieee.std_logic_1164.all;
entity btop is port (ca, cb, d : in std_logic; q : out std_logic_vector(9 downto 0)); end;
architecture str of btop is
  component leaf_c is port (ca, cb, d : in std_logic; q : out std_logic); end component;
  component leaf_x is port (c0, c1, din : in std_logic; dout : out std_logic); end component;
  component mid_c is port (ca, cb, d : in std_logic; q : out std_logic); end component;
  for u, v : leaf_c use entity work.leaf_e(rtl);
  for others : leaf_c use entity work.leaf_f;
  for all : leaf_x use entity work.leaf_e port map (ca => c0, cb => c1, d => din, q => dout);
begin
  u : leaf_c port map (ca => ca, cb => cb, d => d, q => q(0));
  v : component leaf_c port map (ca => cb, cb => ca, d => d, q => q(1));
  w : leaf_c port map (ca => ca, cb => cb, d => d, q => q(2));
  x : leaf_x port map (c0 => ca, c1 => cb, din => d, dout => q(3));
  b : block
    for all : leaf_c use configuration work.leaf_cfg;
  begin
    y : leaf_c port map (ca => ca, cb => cb, d => d, q => q(4));
  end block;
  g : for i in 0 to 3 generate
    z : leaf_c port map (ca => ca, cb => cb, d => d, q => q(5 + i));
  end generate;
  m : mid_c port map (ca => ca, cb => cb, d => d, q => q(9));
end;
