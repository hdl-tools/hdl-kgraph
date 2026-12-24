library ieee; use ieee.std_logic_1164.all;
entity mid_e is
  generic (n : integer := 1);
  port (ca, cb, d : in std_logic; q : out std_logic_vector(3 downto 0));
end;
architecture str of mid_e is
  component leaf_c is port (ca, cb, d : in std_logic; q : out std_logic); end component;
begin
  u : leaf_c port map (ca => ca, cb => cb, d => d, q => q(0));
  v : leaf_c port map (ca => ca, cb => cb, d => d, q => q(1));
  g : for i in 0 to n - 1 generate
    w : leaf_c port map (ca => ca, cb => cb, d => d, q => q(2 + i));
  end generate;
end;
